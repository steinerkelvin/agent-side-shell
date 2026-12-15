"""The plain terminal window Viewer, the config file, and --window / --no-window.

No terminal is started here: what would start one is replaced, and every display is
a made-up name.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from side_shell import backends, cli, config
from side_shell.backends import SideError
from side_shell.backends import terminal as terminal_backend
from side_shell.backends.herdr import HerdrHost, HerdrViewer
from side_shell.backends.kitty import KittyHost, KittyViewer
from side_shell.backends.terminal import TerminalViewer
from side_shell.backends.tmux import TmuxHost, TmuxViewer
from tests.unit import NO_CONFIG

DISPLAY = {"DISPLAY": ":99"}


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class Started:
    """Stands in for subprocess.Popen: records each start; `code` is how it ends.

    None: still running past the wait. A number: exited with it at once. An OSError:
    could not be started.
    """

    def __init__(self, code: int | None | OSError = None):
        self.code = code
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv, **options):
        if isinstance(self.code, OSError):
            raise self.code
        self.calls.append((list(argv), options))
        code = self.code

        class Child:
            def wait(self, timeout=None):
                if code is None:
                    raise subprocess.TimeoutExpired(argv, timeout)
                return code

        return Child()

    def argv(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls]


def starting(code: int | None | OSError = None):
    """A patch of what starts the terminal, and the stand-in it puts there."""
    started = Started(code)
    return mock.patch.object(terminal_backend.subprocess, "Popen", started), started


class App:
    """`herdr-app ls`: a window or none."""

    def __init__(self, window: bool):
        self.window = window
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str, **limits) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            if self.window:
                return done(json.dumps({"spaces": []}))
            return done("", 1, "no Herdr window")
        return done()


def viewer(environ: dict[str, str] | None = None, **settings) -> TerminalViewer:
    return TerminalViewer(
        HerdrHost(done),
        done,
        {**DISPLAY, **(environ or {})},
        config.Settings(**settings),
    )


class ConfigTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.environ = {"XDG_CONFIG_HOME": tmp.name}
        self.file = Path(tmp.name, "side", "config.toml")

    def write(self, text: str) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(text)

    def test_where_it_is(self):
        self.assertEqual(config.path(self.environ), self.file)
        home = {"HOME": "/h"}
        self.assertEqual(config.path(home), Path("/h/.config/side/config.toml"))
        # Not absolute: ignored, as XDG says.
        relative = {"HOME": "/h", "XDG_CONFIG_HOME": "rel"}
        self.assertEqual(config.path(relative), Path("/h/.config/side/config.toml"))

    def test_no_file_is_the_defaults(self):
        self.assertEqual(config.load(self.environ), config.Settings())
        self.assertTrue(config.Settings().open_window)
        self.assertIsNone(config.Settings().terminal)

    def test_both_keys_are_read_and_unknown_ones_ignored(self):
        self.write('terminal = "ghostty --x"\nopen_window = false\nlater = 3\n')
        got = config.load(self.environ)
        self.assertEqual(
            got, config.Settings(terminal="ghostty --x", open_window=False)
        )

    def test_an_empty_terminal_sets_nothing(self):
        self.write('terminal = "  "\n')
        self.assertIsNone(config.load(self.environ).terminal)

    def test_a_file_that_does_not_parse_names_the_file(self):
        self.write("terminal = \n")
        with self.assertRaises(SideError) as caught:
            config.load(self.environ)
        message = str(caught.exception)
        self.assertTrue(message.startswith(f"{self.file}: not valid TOML"), message)
        self.assertNotIn("\n", message)

    def test_a_file_that_cannot_be_read_names_the_file(self):
        def message() -> str:
            with self.assertRaises(SideError) as caught:
                config.load(self.environ)
            return str(caught.exception)

        self.file.mkdir(parents=True)
        self.assertTrue(message().startswith(f"{self.file}: cannot read it: "))
        self.file.rmdir()
        self.write("")
        self.file.chmod(0)
        if os.access(self.file, os.R_OK):
            self.skipTest("this user reads any file")
        self.assertEqual(message(), f"{self.file}: cannot read it: Permission denied")

    def test_a_file_that_is_not_utf_8_is_not_valid_toml(self):
        self.file.parent.mkdir(parents=True)
        self.file.write_bytes(b"\xff\xfe")
        with self.assertRaises(SideError) as caught:
            config.load(self.environ)
        message = str(caught.exception)
        self.assertTrue(message.startswith(f"{self.file}: not valid TOML"), message)
        self.assertNotIn("\n", message)

    def test_a_value_of_the_wrong_type_names_the_file_and_the_key(self):
        for text, key, wanted in (
            ("terminal = 3\n", "terminal", "a string"),
            ('open_window = "no"\n', "open_window", "true or false"),
            ("open_window = 0\n", "open_window", "true or false"),
        ):
            with self.subTest(text):
                self.write(text)
                with self.assertRaisesRegex(SideError, f"`{key}` must be {wanted}"):
                    config.load(self.environ)
                with self.assertRaisesRegex(SideError, str(self.file)):
                    config.load(self.environ)

    def test_main_stops_on_a_bad_file_before_anything_starts(self):
        self.write("open_window = 1\n")
        calls: list[tuple[str, ...]] = []

        def answer(*argv: str, **limits):
            calls.append(argv)
            return done(json.dumps({"address": "t9"}))

        from side_shell import cfork

        for argv, entry in (
            (["side"], cli.main),
            (["side", "new"], cli.main),
            (["side", "2"], cli.main),
            (["side", "fork"], cli.main),
            (["cfork"], cfork.main),
        ):
            with (
                self.subTest(argv),
                tempfile.TemporaryDirectory() as tmp,
                mock.patch.dict(
                    os.environ,
                    {
                        **self.environ,
                        **DISPLAY,
                        "XDG_RUNTIME_DIR": tmp,
                        "HC_TERMINAL_ID": "t2",
                    },
                    clear=True,
                ),
                mock.patch.object(cli, "run", answer),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(entry(), 1)
            self.assertEqual(err.getvalue().count("\n"), 1, err.getvalue())
            self.assertIn(f"side: {self.file}: `open_window`", err.getvalue())
            self.assertEqual(calls, [])


class TerminalChoiceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bin = Path(tmp.name)

    def on_path(self, *programs: str) -> dict[str, str]:
        for program in programs:
            path = self.bin / program
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
        return {"PATH": str(self.bin)}

    def words(self, environ: dict[str, str], **settings) -> list[str]:
        return viewer(environ, **settings).terminal()[0]

    def test_side_terminal_then_the_file_then_terminal_then_path(self):
        path = self.on_path("kitty")
        every = {**path, "SIDE_TERMINAL": "a", "TERMINAL": "c"}
        self.assertEqual(self.words(every, terminal="b"), ["a"])
        without_side = {**path, "TERMINAL": "c"}
        self.assertEqual(self.words(without_side, terminal="b"), ["b"])
        self.assertEqual(self.words(without_side), ["c"])
        self.assertEqual(self.words(path), ["kitty"])
        # Set but empty is not set.
        empty = {**path, "SIDE_TERMINAL": "", "TERMINAL": " "}
        self.assertEqual(self.words(empty), ["kitty"])

    def test_the_presets_are_tried_in_order(self):
        self.assertEqual(
            self.words(self.on_path("i3-sensible-terminal")), ["i3-sensible-terminal"]
        )
        self.assertEqual(self.words(self.on_path("ghostty")), ["ghostty"])
        self.assertEqual(self.words(self.on_path("kitty")), ["kitty"])

    def test_none_found_says_how_to_name_one(self):
        with self.assertRaisesRegex(
            SideError, "no terminal program found.*SIDE_TERMINAL"
        ):
            viewer({"PATH": str(self.bin)}).terminal()

    def test_a_value_is_split_as_a_shell_would(self):
        environ = {"SIDE_TERMINAL": "ghostty --title='side shell' --x"}
        self.assertEqual(
            viewer(environ).command("t9"),
            ["ghostty", "--title=side shell", "--x", "-e", "hc", "attach", "t9"],
        )

    def test_a_placeholder_takes_the_attach_command(self):
        environ = {"SIDE_TERMINAL": "foot --app-id side {} --and-more"}
        self.assertEqual(
            viewer(environ).command("t9"),
            ["foot", "--app-id", "side", "hc", "attach", "t9", "--and-more"],
        )

    def test_a_placeholder_inside_a_word_takes_the_command_quoted(self):
        environ = {"SIDE_TERMINAL": "sh -c 'exec {}'"}
        self.assertEqual(
            viewer(environ).command("a b"),
            ["sh", "-c", "exec hc attach 'a b'"],
        )
        environ = {"SIDE_TERMINAL": "foo --cmd={}"}
        self.assertEqual(viewer(environ).command("t9"), ["foo", "--cmd=hc attach t9"])

    def test_every_placeholder_is_replaced(self):
        environ = {"SIDE_TERMINAL": "x {} y {}"}
        self.assertEqual(
            viewer(environ).command("t9"),
            ["x", "hc", "attach", "t9", "y", "hc", "attach", "t9"],
        )

    def test_a_value_that_names_no_program_says_so(self):
        for value in ('""', "{}", "{} --x"):
            with self.subTest(value):
                with self.assertRaisesRegex(
                    SideError, "^SIDE_TERMINAL names no program"
                ):
                    viewer({"SIDE_TERMINAL": value}).terminal()
        with self.assertRaisesRegex(SideError, "`terminal` in .* names no program"):
            viewer({}, terminal="''").terminal()

    def test_a_preset_gets_dash_e(self):
        self.assertEqual(
            viewer(self.on_path("ghostty")).command("t9"),
            ["ghostty", "-e", "hc", "attach", "t9"],
        )

    def test_a_value_that_does_not_split_names_where_it_came_from(self):
        with self.assertRaisesRegex(SideError, "^SIDE_TERMINAL does not parse"):
            viewer({"SIDE_TERMINAL": "kitty 'open"}).terminal()
        with self.assertRaisesRegex(SideError, "`terminal` in .*config.toml"):
            viewer({}, terminal="kitty 'open").terminal()


class ShowTests(unittest.TestCase):
    def test_it_starts_detached_with_what_picks_the_core(self):
        environ = {
            "SIDE_TERMINAL": "ghostty",
            "HC_SESSION": "work",
            "HC_SOCKET": "",
            "XDG_RUNTIME_DIR": "/run/user/7",
            "KEEP": "me",
        }
        patch, started = starting()
        with patch:
            self.assertTrue(viewer(environ).show("t9", "right"))
        ((argv, options),) = started.calls
        self.assertEqual(argv, ["ghostty", "-e", "hc", "attach", "t9"])
        self.assertTrue(options["start_new_session"])
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(options[stream], subprocess.DEVNULL)
        env = options["env"]
        self.assertEqual(env["HC_SESSION"], "work")
        # A selector this process lacks is removed: a left-over one picks another core.
        self.assertNotIn("HC_SOCKET", env)
        self.assertEqual(env["XDG_RUNTIME_DIR"], "/run/user/7")
        self.assertEqual(env["KEEP"], "me")
        self.assertEqual(env["DISPLAY"], ":99")

    def test_every_place_is_a_new_os_window(self):
        for place in ("right", "tab", "window"):
            patch, started = starting()
            with self.subTest(place), patch:
                viewer({"SIDE_TERMINAL": "kitty"}).show("t9", place)  # type: ignore[arg-type]
                self.assertEqual(
                    started.argv(), [["kitty", "-e", "hc", "attach", "t9"]]
                )

    def test_one_that_hands_off_and_exits_cleanly_counts_as_opened(self):
        patch, _ = starting(0)
        with patch:
            self.assertTrue(viewer({"SIDE_TERMINAL": "kitty"}).show("t9", "right"))

    def test_one_that_fails_at_once_is_an_error(self):
        patch, _ = starting(1)
        with patch, self.assertRaisesRegex(SideError, "^kitty exited at once.*1$"):
            viewer({"SIDE_TERMINAL": "/opt/bin/kitty"}).show("t9", "right")

    def test_one_that_cannot_start_is_an_error(self):
        patch, _ = starting(FileNotFoundError(2, "No such file or directory"))
        with patch, self.assertRaisesRegex(SideError, "^cannot start nope: No such"):
            viewer({"SIDE_TERMINAL": "nope"}).show("t9", "right")

    def test_it_finds_nothing_and_says_how_to_attach(self):
        view = viewer()
        self.assertIsNone(view.find_pane("t9"))
        self.assertIsNone(view.focus("t9"))
        self.assertFalse(view.finds_views)
        self.assertEqual(view.attach_line("t9"), "Attach it with: hc attach t9")

    def test_a_side_typed_in_the_shell_gets_the_display_and_the_terminal(self):
        environ = {"WAYLAND_DISPLAY": "w-1", "SIDE_TERMINAL": "foot", "OTHER": "x"}
        self.assertEqual(
            viewer(environ).shell_env(),
            {"DISPLAY": ":99", "WAYLAND_DISPLAY": "w-1", "SIDE_TERMINAL": "foot"},
        )

    def test_a_host_with_no_attach_command_is_refused(self):
        class NoAttach(HerdrHost):
            def attach_argv(self, address: str) -> list[str]:
                return []

        with self.assertRaisesRegex(SideError, "no attach command"):
            TerminalViewer(NoAttach(done), done, DISPLAY)


class WindowWantedTests(unittest.TestCase):
    def test_a_display_and_the_default_open_a_window(self):
        self.assertFalse(viewer().no_window())

    def test_no_display_opens_none(self):
        for environ in ({}, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            with self.subTest(environ):
                view = TerminalViewer(HerdrHost(done), done, environ, config.Settings())
                self.assertTrue(view.no_window())
                self.assertEqual(
                    view.no_window_note("t9"),
                    "No display to open a terminal window on.\nAttach it with: hc attach t9",
                )
        self.assertFalse(viewer({"DISPLAY": "", "WAYLAND_DISPLAY": "w"}).no_window())

    def test_open_window_false_opens_none_unless_window_is_asked_for(self):
        view = viewer(open_window=False)
        self.assertTrue(view.no_window())
        self.assertRegex(
            view.no_window_note("t9"),
            r"^No window opened \(open_window = false in .*config\.toml\)\.\n"
            r"Attach it with: hc attach t9$",
        )
        view.want_window(True)
        self.assertFalse(view.no_window())

    def test_no_window_opens_none_for_this_call(self):
        view = viewer()
        view.want_window(False)
        self.assertTrue(view.no_window())
        self.assertEqual(
            view.no_window_note("t9"),
            "No window opened (--no-window).\nAttach it with: hc attach t9",
        )


class SelectionTests(unittest.TestCase):
    """The terminal Viewer is the last choice, for Herdr only; nothing else changes."""

    def select(self, environ: dict[str, str], window: bool, host=None):
        app = App(window)
        with mock.patch.dict(os.environ, environ, clear=True):
            return backends.select_viewer(host or HerdrHost(app), app, environ), app

    def test_herdr_with_no_app_window_and_a_display_gets_it(self):
        for display in ({"DISPLAY": ":1"}, {"WAYLAND_DISPLAY": "wayland-1"}):
            with self.subTest(display):
                view, app = self.select(display, window=False)
                self.assertIsInstance(view, TerminalViewer)
                self.assertEqual(app.calls, [("herdr-app", "ls")])

    def test_no_display_is_as_before(self):
        for environ in ({}, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            with self.subTest(environ):
                view, app = self.select(environ, window=False)
                self.assertIsInstance(view, HerdrViewer)
                # Nothing is asked of the app when nothing could replace it.
                self.assertEqual(app.calls, [])
                self.assertEqual(
                    view.no_window_note("t9"),
                    "No Herdr app window to show it in.\nAttach it with: hc attach t9",
                )

    def test_herdr_app_users_see_no_change(self):
        view, _ = self.select(DISPLAY, window=True)
        self.assertIsInstance(view, HerdrViewer)

    def test_kitty_comes_first(self):
        environ = {**DISPLAY, "KITTY_LISTEN_ON": "unix:/k"}
        view, _ = self.select(environ, window=False)
        self.assertIsInstance(view, KittyViewer)

    def test_tmux_and_kitty_hosts_never_get_it(self):
        view, app = self.select(DISPLAY, window=False, host=TmuxHost(done))
        self.assertIsInstance(view, TmuxViewer)
        self.assertEqual(app.calls, [])
        environ = {**DISPLAY, "KITTY_LISTEN_ON": "unix:/k", "KITTY_WINDOW_ID": "1"}
        kitty = KittyHost(done, environ)
        view, app = self.select(environ, window=False, host=kitty)
        self.assertIsInstance(view, KittyViewer)

    def test_it_is_chosen_by_name(self):
        for window in (True, False):
            with self.subTest(window=window):
                view, app = self.select({"SIDE_VIEWER": "terminal"}, window)
                self.assertIsInstance(view, TerminalViewer)
                self.assertEqual(app.calls, [])

    def test_it_is_a_viewer_only(self):
        self.assertIn("terminal", backends.BACKENDS)
        with self.assertRaisesRegex(SideError, "terminal is not a host"):
            backends.select_host(done, {"SIDE_HOST": "terminal"})
        # Not detected as a Host from any variable.
        self.assertEqual(backends.host_name({"DISPLAY": ":1"}), "herdr")


class FakeCore:
    """`hc` and `herdr-app` for `side`: no app window; the named shells are live."""

    def __init__(self, live: set[str]):
        self.live = live
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str, **limits) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            return done("", 2, "herdr-app: no Herdr window at /x.sock")
        if argv[:2] == ("hc", "get"):
            if argv[2] not in self.live:
                return done(returncode=1)
            return done(json.dumps({"address": "t9", "state": "live"}))
        if argv[:2] == ("hc", "run"):
            return done(json.dumps({"address": "t9"}))
        return done()

    def started(self) -> list[str]:
        runs = [call for call in self.calls if call[:2] == ("hc", "run")]
        return [call[call.index("--name") + 1] for call in runs]


class OpenTests(unittest.TestCase):
    """`side` under a Herdr core with no app window, on a display."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name, "config", "side", "config.toml")
        self.environ = {
            **DISPLAY,
            "PATH": os.environ.get("PATH", ""),
            "HOME": tmp.name,
            "XDG_RUNTIME_DIR": tmp.name,
            "XDG_CONFIG_HOME": str(Path(tmp.name, "config")),
            "HC_TERMINAL_ID": "t2",
            "SIDE_TERMINAL": "myterm --flag",
        }

    def side(
        self, *args: str, live: frozenset[str] = frozenset(), code=None, **environ
    ) -> tuple[FakeCore, Started, int, str, str]:
        core = FakeCore(set(live))
        patch, started = starting(code)
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.dict(os.environ, {**self.environ, **environ}, clear=True),
            mock.patch.object(cli, "run", core),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            mock.patch.object(sys, "argv", ["side", *args]),
            patch,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = cli.main()
        return core, started, code, out.getvalue(), err.getvalue()

    def test_a_new_shell_opens_in_a_new_window_and_the_line_is_printed(self):
        core, started, code, out, _ = self.side()
        self.assertEqual(code, 0)
        self.assertEqual(core.started(), ["side-t2"])
        self.assertEqual(
            started.argv(), [["myterm", "--flag", "-e", "hc", "attach", "t9"]]
        )
        self.assertEqual(
            out,
            "Opened a new terminal window for it.\nAttach it with: hc attach t9\n"
            "side shell 1: t9\n",
        )
        # The Host started the shell with the Viewer's name and the display.
        run = next(call for call in core.calls if call[:2] == ("hc", "run"))
        self.assertIn("SIDE_VIEWER=terminal", run)
        self.assertIn("DISPLAY=:99", run)

    def test_plain_tab_and_window_all_open_one_window(self):
        for args in ((), ("--tab",), ("--window",), ("new",), ("3",)):
            with self.subTest(args):
                _, started, code, _, _ = self.side(*args)
                self.assertEqual(code, 0)
                self.assertEqual(len(started.calls), 1)

    def test_a_shell_already_open_gets_the_line_and_no_second_window(self):
        for args in ((), ("1",), ("--window",)):
            with self.subTest(args):
                core, started, code, out, _ = self.side(
                    *args, live=frozenset({"side-t2"})
                )
                self.assertEqual(code, 0)
                self.assertEqual(core.started(), [])
                self.assertEqual(started.calls, [])
                self.assertIn("Attach it with: hc attach t9\n", out)
                self.assertIn("cannot find", out)

    def test_new_beside_an_open_one_opens_a_window_for_the_new_one(self):
        core, started, _, _, _ = self.side("new", live=frozenset({"side-t2"}))
        self.assertEqual(core.started(), ["side-t2-2"])
        self.assertEqual(len(started.calls), 1)

    def test_no_window_prints_the_line_only(self):
        core, started, code, out, _ = self.side("--no-window")
        self.assertEqual(code, 0)
        self.assertEqual(core.started(), ["side-t2"])
        self.assertEqual(started.calls, [])
        self.assertEqual(
            out,
            "No window opened (--no-window).\nAttach it with: hc attach t9\n"
            "side shell 1: t9\n",
        )

    def test_the_config_can_turn_it_off_and_window_back_on(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text("open_window = false\n")
        _, started, _, out, _ = self.side()
        self.assertEqual(started.calls, [])
        self.assertIn("open_window = false", out)
        _, started, _, _, _ = self.side("new", "--window")
        self.assertEqual(len(started.calls), 1)

    def test_the_config_names_the_terminal_and_the_variable_wins(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text('terminal = "fromfile {}"\n')
        _, started, _, _, _ = self.side()
        self.assertEqual(
            started.argv(), [["myterm", "--flag", "-e", "hc", "attach", "t9"]]
        )
        del self.environ["SIDE_TERMINAL"]
        _, started, _, _, _ = self.side()
        self.assertEqual(started.argv(), [["fromfile", "hc", "attach", "t9"]])

    def test_no_display_is_exactly_as_before(self):
        del self.environ["DISPLAY"]
        core, started, code, out, _ = self.side()
        self.assertEqual(code, 0)
        self.assertEqual(started.calls, [])
        self.assertEqual(
            out,
            "No Herdr app window to show it in.\nAttach it with: hc attach t9\n"
            "side shell 1: t9\n",
        )

    def test_a_terminal_that_fails_leaves_the_shell_and_says_so(self):
        for code, said in (
            (1, "myterm exited at once with status 1"),
            (FileNotFoundError(2, "No such file or directory"), "cannot start myterm"),
        ):
            with self.subTest(said):
                core, _, exit_code, out, err = self.side(code=code)
                self.assertEqual(exit_code, 0, err)
                self.assertEqual(core.started(), ["side-t2"])
                first, attach, second = out.splitlines()
                self.assertTrue(first.startswith(f"No window opened: {said}"), first)
                self.assertTrue(first.endswith("."), first)
                self.assertEqual(attach, "Attach it with: hc attach t9")
                self.assertEqual(second, "side shell 1: t9")

    def test_no_terminal_anywhere_says_how_to_name_one(self):
        del self.environ["SIDE_TERMINAL"]
        _, _, code, out, _ = self.side(PATH="/nonexistent")
        self.assertEqual(code, 0)
        self.assertIn("no terminal program found", out)
        self.assertIn("Attach it with: hc attach t9", out)

    def test_fork_opens_a_window_and_takes_no_window(self):
        session = {"session_id": "s1", "cwd": self.environ["HOME"], "config_dir": "/c"}
        with (
            mock.patch.object(cli, "read_session", lambda terminal: session),
            mock.patch.object(cli, "direnv_allowed", lambda *_: False),
        ):
            core, started, code, out, _ = self.side("fork")
            self.assertEqual(code, 0)
            self.assertEqual(core.started(), ["fork-t2-1"])
            self.assertEqual(len(started.calls), 1)
            core, started, code, out, _ = self.side("fork", "--no-window")
            self.assertEqual(code, 0)
            self.assertEqual(started.calls, [])
            self.assertIn("(--no-window)", out)
            _, _, code, _, err = self.side("fork", "--window", "--no-window")
            self.assertEqual(code, 2)
            self.assertIn("--window and --no-window", err)


class FlagTests(unittest.TestCase):
    """--no-window where a shell goes in a window already open; the pair together."""

    def refused(self, environ: dict[str, str], app: bool) -> tuple[int, str, list]:
        calls: list[tuple[str, ...]] = []

        def answer(*argv: str, **limits):
            calls.append(argv)
            if argv[0] == "herdr-app" and not app:
                return done("", 2, "no Herdr window")
            return done(json.dumps({"spaces": []}))

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {**environ, **NO_CONFIG, "XDG_RUNTIME_DIR": tmp},
                clear=True,
            ),
            mock.patch.object(cli, "run", answer),
            mock.patch.object(sys, "argv", ["side", "--no-window"]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as err,
        ):
            code = cli.main()
        return code, err.getvalue(), calls

    def test_herdr_app_and_tmux_refuse_no_window_in_one_line(self):
        for environ in (
            {"HC_TERMINAL_ID": "t2", **DISPLAY},
            {"HC_TERMINAL_ID": "t2"},
            {"TMUX_PANE": "%1", "TERM": "tmux-256color", **DISPLAY},
        ):
            with self.subTest(environ):
                code, message, calls = self.refused(environ, app=True)
                self.assertEqual(code, 1)
                self.assertEqual(message.count("\n"), 1, message)
                self.assertRegex(message, r"^side: --no-window: \w+ shows the shell")
                self.assertFalse(any(c[:2] == ("hc", "run") for c in calls))
                self.assertFalse(any("split-window" in c for c in calls))

    def test_kitty_as_host_or_viewer_refuses_no_window(self):
        kitty = KittyHost(done, {"KITTY_LISTEN_ON": "unix:/k", "KITTY_WINDOW_ID": "1"})
        answering = lambda *argv, **limits: done("[]")  # noqa: E731
        for view in (
            KittyViewer(kitty, answering),
            KittyViewer(HerdrHost(done), answering, {"KITTY_LISTEN_ON": "unix:/k"}),
        ):
            with (
                self.subTest(view.own),
                self.assertRaisesRegex(SideError, "--no-window"),
            ):
                cli.check_window(view, False)

    def test_herdr_with_no_window_at_all_lets_no_window_stand(self):
        # No display and no app window: nothing would be opened, as asked.
        view = HerdrViewer(HerdrHost(App(False)), App(False))
        cli.check_window(view, False)

    def test_window_with_no_window_is_an_error(self):
        for argv in (
            ["side", "--window", "--no-window"],
            ["side", "new", "--no-window", "--window"],
            ["side", "fork", "--window", "--no-window"],
        ):
            with (
                self.subTest(argv),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(cli.main(), 2)
            self.assertIn(
                "--window and --no-window cannot be used together", err.getvalue()
            )

    def test_window_is_refused_where_no_os_window_can_be_opened(self):
        with self.assertRaisesRegex(SideError, "^--window needs kitty or a plain"):
            cli.check_place(HerdrViewer(HerdrHost(done), done), "window")
        cli.check_place(viewer(), "window")

    def test_cfork_passes_no_window_on(self):
        with (
            mock.patch.object(cli, "main", lambda: 0),
            mock.patch.object(sys, "argv", ["cfork", "--no-window"]),
        ):
            from side_shell import cfork

            cfork.main()
            self.assertEqual(sys.argv[1:], ["fork", "--tab", "--no-window"])


if __name__ == "__main__":
    unittest.main()
