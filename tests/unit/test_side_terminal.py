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
    """`herdr-app ls`: a window or none; a window shows the agent's terminal t2 unless
    `shows` is False."""

    def __init__(self, window: bool, shows: bool = True):
        self.window = window
        self.shows = shows
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str, **limits) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            if self.window:
                terminals = [{"terminal": "t2", "pane": "p1"}] if self.shows else []
                tabs = [{"terminals": terminals}]
                return done(json.dumps({"spaces": [{"tabs": tabs}]}))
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

    def test_preferred_place_is_a_list_of_places_or_one(self):
        self.write('preferred_place = ["down", "right", "tab"]\n')
        self.assertEqual(
            config.load(self.environ).preferred_place, ("down", "right", "tab")
        )
        self.write('preferred_place = "window"\n')
        self.assertEqual(config.load(self.environ).preferred_place, ("window",))
        self.write("preferred_place = []\n")
        self.assertEqual(config.load(self.environ).preferred_place, ())
        self.assertEqual(config.Settings().preferred_place, ())

    def test_preferred_place_must_name_places(self):
        for text in (
            'preferred_place = "bottom"\n',
            'preferred_place = ["down", 3]\n',
            "preferred_place = true\n",
            'preferred_place = ["left"]\n',
        ):
            with self.subTest(text):
                self.write(text)
                with self.assertRaisesRegex(
                    SideError,
                    r"`preferred_place` must be a place or a list of places "
                    r"\(right, down, tab, window\)$",
                ):
                    config.load(self.environ)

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

    def test_side_terminal_then_the_file_then_terminal(self):
        every = {"SIDE_TERMINAL": "a", "TERMINAL": "c"}
        self.assertEqual(self.words(every, terminal="b"), ["a"])
        self.assertEqual(self.words({"TERMINAL": "c"}, terminal="b"), ["b"])
        self.assertEqual(self.words({"TERMINAL": "c"}), ["c"])
        # Set but empty is not set.
        empty = {"SIDE_TERMINAL": "", "TERMINAL": " "}
        self.assertEqual(self.words(empty, terminal="b"), ["b"])

    def test_nothing_set_is_no_terminal_even_with_some_on_path(self):
        view = viewer(self.on_path("kitty", "ghostty", "i3-sensible-terminal"))
        with self.assertRaisesRegex(terminal_backend.NoTerminal, "^no terminal set$"):
            view.terminal()
        self.assertEqual(
            view.place_problem("window"),
            backends.Problem("no terminal set", terminal_backend.HOW_TO_SET),
        )
        self.assertEqual(
            terminal_backend.HOW_TO_SET,
            "Set one with `side config set terminal <program>`, the SIDE_TERMINAL or"
            " TERMINAL variable, or the value detect.",
        )

    def test_detect_takes_the_terminal_that_shows_the_agents(self):
        for environ, settings in (
            ({"SIDE_TERMINAL": "detect"}, {}),
            ({}, {"terminal": "detect"}),
            ({"SIDE_TERMINAL": " detect "}, {"terminal": "other"}),
        ):
            with (
                self.subTest(environ=environ, settings=settings),
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}),
                mock.patch.object(
                    terminal_backend, "detect", return_value="ghostty"
                ) as found,
            ):
                view = viewer(environ, **settings)
                self.assertEqual(
                    view.command("t9"), ["ghostty", "-e", "hc", "attach", "t9"]
                )
                self.assertEqual(view.opened("window"), "in a new Ghostty window")
                # Looked for once, however often it is asked.
                self.assertIsNone(view.place_problem("window"))
                self.assertEqual(found.call_count, 1)
                self.assertEqual(found.call_args.args[1], "t2")

    def test_a_detected_program_with_braces_in_its_path_is_not_a_template(self):
        program = "/opt/my term/{}/term"
        with (
            mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}),
            mock.patch.object(terminal_backend, "detect", return_value=program),
        ):
            view = viewer({"SIDE_TERMINAL": "detect"})
            self.assertEqual(view.command("t9"), [program, "-e", "hc", "attach", "t9"])

    def test_detect_that_finds_nothing_is_as_nothing_set_and_says_why(self):
        for clients, reason in (
            # A terminal opened with a bare `hc`: nothing names the agent's terminal.
            (
                [],
                "detect found no `hc attach t2` running; a bare `hc` does not say"
                " which terminal it shows",
            ),
            # The attach command runs, under tmux or over ssh.
            (
                [102],
                "detect found `hc attach t2` running, but not under a terminal"
                " program on a display",
            ),
        ):
            with (
                self.subTest(clients),
                mock.patch.dict(os.environ, {"HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}),
                mock.patch.object(terminal_backend, "detect", return_value=None),
                mock.patch.object(
                    terminal_backend, "attach_clients", return_value=clients
                ),
            ):
                view = viewer({"SIDE_TERMINAL": "detect"}, terminal="kitty")
                self.assertEqual(
                    view.place_problem("window"),
                    backends.Problem(reason, terminal_backend.HOW_TO_SET),
                )

    def test_terminal_detect_is_a_program_like_any_other(self):
        # TERMINAL is read by other programs too: there `detect` is only a name.
        with mock.patch.object(terminal_backend, "detect") as found:
            self.assertEqual(self.words({"TERMINAL": "detect"}), ["detect"])
        found.assert_not_called()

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

    def test_a_named_program_gets_dash_e(self):
        self.assertEqual(
            viewer({"TERMINAL": "ghostty"}).command("t9"),
            ["ghostty", "-e", "hc", "attach", "t9"],
        )

    def test_a_value_that_does_not_split_names_where_it_came_from(self):
        with self.assertRaisesRegex(SideError, "^SIDE_TERMINAL does not parse"):
            viewer({"SIDE_TERMINAL": "kitty 'open"}).terminal()
        with self.assertRaisesRegex(SideError, "`terminal` in .*config.toml"):
            viewer({}, terminal="kitty 'open").terminal()


class FakeProc:
    """A /proc of made-up processes: each one's stat, command line, environment, name
    and program file, as Linux gives them."""

    def __init__(self, root: Path):
        self.root = root

    def add(
        self,
        pid: int,
        parent: int,
        argv: list[str],
        tty: int = 0,
        exe: str | None = None,
        comm: str | None = None,
        **env: str,
    ) -> None:
        folder = self.root / str(pid)
        folder.mkdir()
        name = comm or Path(argv[0]).name[:15]
        (folder / "stat").write_text(
            f"{pid} ({name}) S {parent} {pid} {pid} {tty} -1 0"
        )
        (folder / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
        (folder / "environ").write_bytes(
            b"".join(f"{k}={v}".encode() + b"\0" for k, v in env.items())
        )
        (folder / "comm").write_text(name + "\n")
        (folder / "exe").symlink_to(exe or argv[0])


# What picks the core in `side`'s environment, and so in a client on the same one.
CORE = {"HC_SESSION": "work", "XDG_RUNTIME_DIR": "/run/user/7"}
GHOSTTY = "/nix/store/x-ghostty/bin/.ghostty-wrapped"
PTS = 34817


class DetectTests(unittest.TestCase):
    """`detect` reads /proc: here a made-up one."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proc = FakeProc(Path(tmp.name, "proc"))
        self.proc.root.mkdir()
        self.bin = Path(tmp.name, "bin")
        self.bin.mkdir()
        self.environ = {**CORE, "PATH": str(self.bin)}

    def on_path(self, program: str) -> None:
        (self.bin / program).write_text("#!/bin/sh\n")
        (self.bin / program).chmod(0o755)

    def ghostty_showing(self, *client: str, **env: str) -> None:
        """Ghostty (no terminal of its own) runs a shell that runs `client`."""
        self.proc.add(100, 1, [GHOSTTY], DISPLAY=":5")
        self.proc.add(101, 100, ["-zsh"], tty=PTS)
        self.proc.add(102, 101, list(client), tty=PTS, **{**CORE, **env})

    def detect(self, terminal: str = "t2") -> str | None:
        return terminal_backend.detect(
            HerdrHost(done), terminal, self.environ, self.proc.root
        )

    def test_the_terminal_above_the_attach_command_by_its_plain_name(self):
        self.ghostty_showing("hc", "attach", "t2")
        self.on_path("ghostty")
        self.assertEqual(self.detect(), "ghostty")

    def test_not_on_path_it_is_the_program_file(self):
        self.ghostty_showing("/opt/bin/hc", "attach", "t2")
        self.assertEqual(self.detect(), GHOSTTY)

    def test_one_started_from_another_terminal_is_still_found(self):
        # Ghostty started from a shell in some terminal has that one's tty: not the
        # attach command's, which is Ghostty's own.
        self.proc.add(90, 1, ["/usr/bin/foot"], DISPLAY=":5")
        self.proc.add(91, 90, ["zsh"], tty=PTS + 1)
        self.proc.add(100, 91, [GHOSTTY], tty=PTS + 1, DISPLAY=":5")
        self.proc.add(101, 100, ["zsh"], tty=PTS)
        self.proc.add(102, 101, ["hc", "attach", "t2"], tty=PTS, **CORE)
        self.assertEqual(self.detect(), GHOSTTY)

    def test_another_terminal_or_a_bare_attach_is_not_taken(self):
        self.ghostty_showing("hc", "attach", "t3")
        self.assertIsNone(self.detect())
        self.proc.add(200, 1, ["kitty"], DISPLAY=":5")
        self.proc.add(201, 200, ["hc", "attach"], tty=PTS + 2, **CORE)
        self.assertIsNone(self.detect())

    def test_a_client_of_another_core_is_not_taken(self):
        for env in ({"HC_SESSION": "other"}, {"XDG_RUNTIME_DIR": "/run/user/8"}):
            with self.subTest(env):
                for entry in list(self.proc.root.iterdir()):
                    for file in entry.iterdir():
                        file.unlink()
                    entry.rmdir()
                self.ghostty_showing("hc", "attach", "t2", **env)
                self.assertIsNone(self.detect())

    def test_a_multiplexer_or_a_remote_login_is_not_a_window(self):
        for exe, comm in (
            ("/usr/bin/tmux", "tmux: server"),
            ("/usr/bin/screen", None),
            # Installed under its version: only its name says what it is.
            ("/usr/bin/screen-4.9.1", "screen"),
            ("/usr/bin/zellij", None),
            ("/usr/bin/dtach", None),
            ("/usr/bin/abduco", None),
            # An `hc attach` typed in a shell inside another Herdr terminal.
            ("/usr/bin/herdr-core", None),
            ("/usr/bin/hc", None),
            ("/usr/sbin/sshd", None),
            ("/usr/lib/sshd-session", None),
            ("/usr/bin/mosh-server", None),
        ):
            with self.subTest(exe):
                proc = FakeProc(Path(tempfile.mkdtemp(dir=self.proc.root.parent)))
                proc.add(100, 1, [exe], comm=comm, DISPLAY=":5")
                proc.add(101, 100, ["zsh"], tty=PTS)
                proc.add(102, 101, ["hc", "attach", "t2"], tty=PTS, **CORE)
                found = terminal_backend.detect(
                    HerdrHost(done), "t2", self.environ, proc.root
                )
                self.assertIsNone(found)

    def test_a_terminal_with_no_display_is_not_a_window(self):
        self.proc.add(100, 1, [GHOSTTY], HOME="/h")
        self.proc.add(101, 100, ["hc", "attach", "t2"], tty=PTS, **CORE)
        self.assertIsNone(self.detect())
        # WAYLAND_DISPLAY is a display too.
        (self.proc.root / "100" / "environ").write_bytes(b"WAYLAND_DISPLAY=wl-0\0")
        self.assertEqual(self.detect(), GHOSTTY)

    def test_a_terminal_whose_program_was_replaced_while_it_runs(self):
        # An upgrade replaces the file; Linux then adds " (deleted)" to the link.
        installed = self.bin.parent / "opt" / "term"
        installed.parent.mkdir()
        installed.write_text("#!/bin/sh\n")
        installed.chmod(0o755)
        for exe, on_path, found in (
            (GHOSTTY, "ghostty", "ghostty"),
            (str(installed), None, str(installed)),
            ("/gone/bin/term", None, None),
        ):
            with self.subTest(exe):
                for entry in list(self.proc.root.iterdir()):
                    for file in entry.iterdir():
                        file.unlink()
                    entry.rmdir()
                if on_path:
                    self.on_path(on_path)
                self.proc.add(100, 1, [exe], exe=exe + " (deleted)", DISPLAY=":5")
                self.proc.add(101, 100, ["hc", "attach", "t2"], tty=PTS, **CORE)
                self.assertEqual(self.detect(), found)

    def test_a_process_that_cannot_be_read_is_passed_over(self):
        self.ghostty_showing("hc", "attach", "t2")
        (self.proc.root / "101" / "stat").unlink()
        self.assertIsNone(self.detect())

    def test_only_this_users_processes_are_read(self):
        self.ghostty_showing("hc", "attach", "t2")
        mine = terminal_backend.own_process
        with mock.patch.object(
            terminal_backend,
            "own_process",
            lambda proc, pid: pid != 100 and mine(proc, pid),
        ):
            self.assertIsNone(self.detect())
        with mock.patch.object(
            terminal_backend,
            "own_process",
            lambda proc, pid: pid != 102 and mine(proc, pid),
        ):
            self.assertIsNone(self.detect())

    def test_nothing_at_all_is_none(self):
        self.assertIsNone(self.detect())
        self.assertIsNone(
            terminal_backend.detect(
                HerdrHost(done), "t2", self.environ, Path("/nonexistent/proc")
            )
        )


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

    def test_it_finds_nothing_and_opens_only_windows(self):
        view = viewer()
        self.assertIsNone(view.find_pane("t9"))
        self.assertIsNone(view.focus("t9"))
        self.assertFalse(view.finds_views)
        self.assertEqual(view.places, ("window",))

    def test_the_line_names_the_terminal_as_a_person_does(self):
        for value, name in (
            ("ghostty --x", "Ghostty"),
            ("/nix/store/abc-ghostty/bin/.ghostty-wrapped", "Ghostty"),
            ("kitty", "kitty"),
            ("foot {}", "foot"),
        ):
            with self.subTest(value):
                view = viewer({"SIDE_TERMINAL": value})
                self.assertEqual(view.opened("window"), f"in a new {name} window")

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
    def choose(self, *args, **settings) -> cli.Choice:
        view = viewer({"SIDE_TERMINAL": "myterm"})
        return cli.choose_place(view, *args, settings=config.Settings(**settings))

    def test_a_display_and_the_default_open_a_window(self):
        self.assertFalse(viewer().no_window())
        self.assertEqual(self.choose(), cli.Choice("window"))

    def test_no_display_opens_none(self):
        for environ in ({}, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            with self.subTest(environ):
                view = TerminalViewer(HerdrHost(done), done, environ, config.Settings())
                self.assertTrue(view.no_window())
                self.assertEqual(
                    view.no_window_note(), "No display to open a terminal window on."
                )
        self.assertFalse(viewer({"DISPLAY": "", "WAYLAND_DISPLAY": "w"}).no_window())

    def test_open_window_false_opens_none_unless_window_is_asked_for(self):
        got = self.choose(open_window=False)
        self.assertIsNone(got.place)
        (note,) = got.notes
        self.assertRegex(
            note, r"^No window opened \(open_window = false in .*config\.toml\)\.$"
        )
        # A flag is a demand for this call.
        self.assertEqual(self.choose("window", open_window=False).place, "window")

    def test_no_window_opens_none_for_this_call(self):
        view = viewer({"SIDE_TERMINAL": "myterm"})
        got = cli.choose_place(view, None, config.Settings(), no_window=True)
        self.assertEqual(
            got, cli.Choice(None, notes=("No window opened (--no-window).",))
        )

    def test_a_place_it_never_opens_is_skipped_quietly_unless_configured(self):
        self.assertEqual(self.choose(preferred_place=("window",)).notes, ())
        got = self.choose(preferred_place=("down", "tab"))
        self.assertEqual(got.place, "window")
        self.assertEqual(
            got.notes,
            (
                "down not possible here (a plain terminal window cannot open a split"
                " below).",
                "tab not possible here (a plain terminal window cannot open a new tab).",
            ),
        )

    def test_a_preferred_window_the_off_switch_takes_out_is_said_to_be_skipped(self):
        class EveryPlace:
            title = "kitty"
            places = backends.PLACES

            def no_window(self) -> bool:
                return False

            def place_problem(self, place):
                return None

        for kwargs, off in (
            ({"settings": config.Settings(preferred_place=("window",))}, "--no-window"),
            (
                {
                    "settings": config.Settings(
                        preferred_place=("window",), open_window=False
                    )
                },
                "open_window = false in ",
            ),
        ):
            with self.subTest(off):
                no_window = off == "--no-window"
                got = cli.choose_place(
                    EveryPlace(), None, no_window=no_window, **kwargs
                )
                self.assertEqual(got.place, "right")
                (note,) = got.notes
                self.assertTrue(
                    note.startswith(f"window not possible here ({off}"), note
                )
        # Here no other place can be opened: the same line, and no second one.
        got = self.choose(preferred_place=("window",), open_window=False)
        self.assertIsNone(got.place)
        (note,) = got.notes
        self.assertRegex(
            note, r"^window not possible here \(open_window = false in .*\)\.$"
        )


class SelectionTests(unittest.TestCase):
    """The terminal Viewer is the last choice, for Herdr only; nothing else changes."""

    def select(
        self, environ: dict[str, str], window: bool, host=None, shows: bool = True
    ):
        app = App(window, shows)
        environ = {"HC_TERMINAL_ID": "t2", **environ}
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
                # The app is asked once, whatever is asked of it after.
                self.assertTrue(view.no_window())
                self.assertEqual(app.calls, [("herdr-app", "ls")])
                self.assertEqual(
                    view.no_window_note(), "No Herdr app window to show it in."
                )

    def test_herdr_app_users_see_no_change(self):
        view, _ = self.select(DISPLAY, window=True)
        self.assertIsInstance(view, HerdrViewer)
        self.assertFalse(view.no_window())

    def test_an_app_that_does_not_show_the_agents_terminal_counts_as_absent(self):
        view, app = self.select(DISPLAY, window=True, shows=False)
        self.assertIsInstance(view, TerminalViewer)
        self.assertEqual(app.calls, [("herdr-app", "ls")])
        # No display: no window, and the attach command.
        view, _ = self.select({}, window=True, shows=False)
        self.assertIsInstance(view, HerdrViewer)
        self.assertTrue(view.no_window())
        got = cli.choose_place(view)
        self.assertEqual(
            got,
            cli.Choice(
                None,
                window=False,
                notes=("The Herdr app does not show the agent's terminal.",),
            ),
        )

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
        self.assertEqual(out, "side shell 1 (t9) opened in a new myterm window.\n")
        # The Host started the shell with the Viewer's name and the display.
        run = next(call for call in core.calls if call[:2] == ("hc", "run"))
        self.assertIn("SIDE_VIEWER=terminal", run)
        self.assertIn("DISPLAY=:99", run)

    def test_plain_window_new_and_a_number_open_one_window(self):
        for args in ((), ("--window",), ("new",), ("3",)):
            with self.subTest(args):
                _, started, code, _, _ = self.side(*args)
                self.assertEqual(code, 0)
                self.assertEqual(len(started.calls), 1)

    def test_a_place_it_cannot_open_is_refused_and_nothing_starts(self):
        for flag, noun in (
            ("--right", "a split to the right"),
            ("--down", "a split below"),
            ("--tab", "a new tab"),
        ):
            with self.subTest(flag):
                core, started, code, out, err = self.side(flag)
                self.assertEqual(code, 1)
                self.assertEqual(
                    err,
                    f"side: {flag} not possible here (a plain terminal window cannot"
                    f" open {noun}).\n",
                )
                self.assertEqual((core.started(), started.calls, out), ([], [], ""))

    def test_a_shell_already_open_gets_the_line_and_no_second_window(self):
        # `myterm` stands for a terminal that is installed.
        installed = mock.patch.object(
            terminal_backend.TerminalViewer, "startable", lambda self: True
        )
        for args in ((), ("1",)):
            with self.subTest(args), installed:
                core, started, code, out, _ = self.side(
                    *args, live=frozenset({"side-t2"})
                )
                self.assertEqual(code, 0)
                self.assertEqual(core.started(), [])
                self.assertEqual(started.calls, [])
                self.assertEqual(
                    out,
                    "side shell 1 is already running (t9). side did not open a window"
                    " for it this time.\n"
                    "To see it: side 1 --window, or hc attach t9\n",
                )

    def test_the_window_flag_is_not_named_for_a_terminal_that_is_not_installed(self):
        self.environ["SIDE_TERMINAL"] = "no-such-terminal-here"
        _, _, code, out, _ = self.side(live=frozenset({"side-t2"}))
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            "side shell 1 is already running (t9). side did not open a window"
            " for it this time. To see it: hc attach t9\n",
        )

    def test_the_window_flag_is_named_only_where_it_would_open_one(self):
        # No terminal set: `side 1 --window` would be refused, so it is not offered.
        del self.environ["SIDE_TERMINAL"]
        _, _, code, out, _ = self.side(live=frozenset({"side-t2"}))
        self.assertEqual(code, 0)
        self.assertEqual(
            out,
            "side shell 1 is already running (t9). side did not open a window"
            " for it this time. To see it: hc attach t9\n",
        )

    def test_window_demanded_for_a_shell_already_open_opens_one(self):
        core, started, code, out, _ = self.side("--window", live=frozenset({"side-t2"}))
        self.assertEqual(code, 0)
        self.assertEqual(core.started(), [])
        self.assertEqual(len(started.calls), 1)
        self.assertEqual(out, "side shell 1 (t9) opened in a new myterm window.\n")

    def test_a_demanded_window_that_fails_is_an_error(self):
        core, _, code, out, err = self.side("--window", code=1)
        self.assertEqual(code, 1)
        # The shell this run started is ended again: a demand leaves nothing behind.
        self.assertEqual(core.started(), ["side-t2"])
        self.assertIn(("hc", "kill", "t9"), core.calls)
        self.assertEqual(out, "")
        self.assertIn("--window not possible here (myterm exited at once", err)

    def test_a_demanded_window_that_fails_keeps_a_shell_that_was_running(self):
        core, _, code, _, err = self.side(
            "--window", code=1, live=frozenset({"side-t2"})
        )
        self.assertEqual(code, 1)
        self.assertNotIn(("hc", "kill", "t9"), core.calls)
        self.assertIn("--window not possible here", err)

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
            "No window opened (--no-window).\n"
            "side shell 1 (t9) started with no window. Attach it with:\n"
            "hc attach t9\n",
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
            "No Herdr app window to show it in.\n"
            "side shell 1 (t9) started with no window. Attach it with:\n"
            "hc attach t9\n",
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
                first, second, attach = out.splitlines()
                self.assertTrue(first.startswith(f"No window opened: {said}"), first)
                self.assertTrue(first.endswith("."), first)
                self.assertEqual(
                    second, "side shell 1 (t9) started with no window. Attach it with:"
                )
                self.assertEqual(attach, "hc attach t9")

    def test_no_terminal_anywhere_says_how_to_name_one(self):
        del self.environ["SIDE_TERMINAL"]
        core, started, code, out, _ = self.side()
        self.assertEqual(code, 0)
        self.assertEqual(core.started(), ["side-t2"])
        self.assertEqual(started.calls, [])
        self.assertEqual(
            out,
            "window not possible here (no terminal set).\n"
            f"{terminal_backend.HOW_TO_SET}\n"
            "side shell 1 (t9) started with no window. Attach it with:\n"
            "hc attach t9\n",
        )
        # A flag demands a window: refused, and nothing starts.
        core, started, code, out, err = self.side("--window")
        self.assertEqual((code, core.started(), out), (1, [], ""))
        self.assertEqual(
            err,
            "side: --window not possible here (no terminal set)."
            f" {terminal_backend.HOW_TO_SET}\n",
        )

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
    """--no-window only takes `window` out; the pair together is an error."""

    def test_no_window_is_accepted_where_shells_go_in_panes(self):
        answering = lambda *argv, **limits: done("[]")  # noqa: E731
        environ = {"KITTY_LISTEN_ON": "unix:/k", "KITTY_WINDOW_ID": "1"}
        kitty = KittyHost(answering, environ)
        for view in (
            HerdrViewer(HerdrHost(App(True)), App(True)),
            TmuxViewer(TmuxHost(answering), answering),
            KittyViewer(kitty, answering),
            KittyViewer(HerdrHost(done), answering, {"KITTY_LISTEN_ON": "unix:/k"}),
        ):
            with self.subTest(view.name):
                got = cli.choose_place(view, None, config.Settings(), no_window=True)
                self.assertEqual(got, cli.Choice("right", rest=("down", "tab")))

    def test_herdr_with_no_window_at_all_lets_no_window_stand(self):
        # No display and no app window: nothing would be opened, as asked.
        view = HerdrViewer(HerdrHost(App(False)), App(False))
        got = cli.choose_place(view, None, config.Settings(), no_window=True)
        self.assertEqual(
            got,
            cli.Choice(
                None, window=False, notes=("No Herdr app window to show it in.",)
            ),
        )
        # A flag cannot be had there.
        with self.assertRaisesRegex(
            SideError,
            r"^--tab not possible here \(no Herdr app window to show it in\)\.$",
        ):
            cli.choose_place(view, "tab")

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
        with self.assertRaisesRegex(
            SideError,
            r"^--window not possible here \(the Herdr app cannot open a new OS window\)\.$",
        ):
            cli.choose_place(HerdrViewer(HerdrHost(done), done), "window")
        view = viewer({"SIDE_TERMINAL": "myterm"})
        self.assertEqual(
            cli.choose_place(view, "window"), cli.Choice("window", demanded=True)
        )

    def test_two_places_are_an_error(self):
        for argv in (
            ["side", "--tab", "--down"],
            ["side", "fork", "--right", "--window"],
        ):
            with (
                self.subTest(argv),
                mock.patch.object(sys, "argv", argv),
                contextlib.redirect_stderr(io.StringIO()) as err,
            ):
                self.assertEqual(cli.main(), 2)
            self.assertIn("cannot be used together: one place per call", err.getvalue())

    def test_cfork_passes_no_window_on(self):
        with (
            mock.patch.object(cli, "main", lambda: 0),
            mock.patch.object(sys, "argv", ["cfork", "--no-window"]),
        ):
            from side_shell import cfork

            cfork.main()
            self.assertEqual(sys.argv[1:], ["fork", "--no-window"])

    def test_cfork_takes_any_place_flag_in_place_of_the_tab(self):
        for flag in ("--right", "--down", "--window"):
            with (
                self.subTest(flag),
                mock.patch.object(cli, "main", lambda: 0),
                mock.patch.object(sys, "argv", ["cfork", flag, "go", "--", "--tab"]),
            ):
                from side_shell import cfork

                cfork.main()
                self.assertEqual(sys.argv[1:], ["fork", flag, "go", "--", "--tab"])


if __name__ == "__main__":
    unittest.main()
