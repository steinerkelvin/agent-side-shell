"""kitty as the Host and its own Viewer, with a fake `kitty @`: the calls it makes."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from side_shell import backends, cli, config
from side_shell.backends import SideError
from side_shell.backends.herdr import HerdrHost
from side_shell.backends.kitty import KittyHost, KittyViewer, own_address
from side_shell.backends.tmux import TmuxHost
from tests.unit import NO_CONFIG

SOCKET = "unix:/run/kitty-41"
ENV = {"KITTY_LISTEN_ON": SOCKET, "KITTY_WINDOW_ID": "1", "KITTY_PID": "41"}
UNREACHABLE = f"Error: Failed to connect to {SOCKET} with error: refused\n"


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def window(
    id: int,
    *front: list[str],
    focused: bool = False,
    cwd: str = "/work",
    **user_vars: str,
) -> dict:
    """A window of `kitty @ ls`; `front` is its foreground processes, oldest first."""
    return {
        "id": id,
        "cmdline": ["/bin/zsh"],
        "cwd": cwd,
        "is_focused": focused,
        "is_active": focused,
        "user_vars": user_vars,
        "foreground_processes": [
            {"pid": 100 + n, "cmdline": argv, "cwd": f"{cwd}/{n}"}
            for n, argv in enumerate(front)
        ],
    }


def listing(
    *windows: dict, layout: str = "splits", enabled: tuple[str, ...] = ()
) -> list[dict]:
    return [
        {
            "id": 1,
            "is_focused": True,
            "is_active": True,
            "tabs": [
                {
                    "id": 1,
                    "is_focused": True,
                    "is_active": True,
                    "layout": layout,
                    "enabled_layouts": list(enabled or (layout,)),
                    "windows": list(windows),
                }
            ],
        }
    ]


class Kitty:
    """Answers `kitty @ --to SOCKET`, recording each call."""

    def __init__(
        self, *windows: dict, layout: str = "splits", enabled: tuple[str, ...] = ()
    ):
        self.ls = done(json.dumps(listing(*windows, layout=layout, enabled=enabled)))
        self.launch = done("7\n")
        self.text = {"screen": "a\rb\nc\n\n", "all": "h1\nh2\nh3\na\rb\nc\n\n"}
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        assert argv[:4] == ("kitty", "@", "--to", SOCKET), argv
        match argv[4]:
            case "ls":
                return self.ls
            case "launch":
                return self.launch
            case "get-text":
                return done(self.text[argv[argv.index("--extent") + 1]])
            case _:
                return done()

    def sent(self, verb: str) -> list[tuple[str, ...]]:
        return [call[5:] for call in self.calls if call[4] == verb]


AGENT = window(1, ["/usr/bin/claude"], focused=True)
SHELL = window(4, ["python3", "-I", "/x/side_shell/recorder.py"], side_name="side-1")


def host(kitty: Kitty | None = None, **environ: str) -> tuple[KittyHost, Kitty]:
    kitty = kitty or Kitty(AGENT, SHELL)
    return KittyHost(kitty, {**ENV, **environ}), kitty


class SelectionTests(unittest.TestCase):
    def test_a_kitty_window_is_kitty(self):
        with mock.patch.dict(os.environ, ENV, clear=True):
            found = backends.select_host(done, ENV)
            self.assertIsInstance(found, KittyHost)
            viewer = backends.select_viewer(found, done, ENV)
        self.assertIsInstance(viewer, KittyViewer)
        self.assertIs(viewer.host, found)
        self.assertTrue(viewer.own)
        self.assertEqual(viewer.socket, SOCKET)
        self.assertEqual(backends.host_name({"SIDE_HOST": "kitty"}), "kitty")

    def test_herdr_and_tmux_win_where_their_terminal_is_this_one(self):
        kitty = {"KITTY_WINDOW_ID": "1", "TERM": "xterm-kitty"}
        # A Herdr terminal of a core started in kitty inherited the window's variable.
        self.assertEqual(backends.host_name({**kitty, "HC_TERMINAL_ID": "t2"}), "herdr")
        # tmux in a kitty window is tmux; a kitty started from tmux is kitty.
        tmux = {"TMUX_PANE": "%1", "TERM": "tmux-256color"}
        self.assertEqual(backends.host_name({**kitty, **tmux}), "tmux")
        self.assertEqual(backends.host_name({**kitty, "TMUX_PANE": "%1"}), "kitty")
        both = {**kitty, "TMUX_PANE": "%1", "HC_TERMINAL_ID": "t2"}
        self.assertEqual(backends.host_name(both), "herdr")
        self.assertEqual(backends.host_name({**both, "SIDE_HOST": "kitty"}), "kitty")

    def test_it_cannot_hold_a_message_or_notify(self):
        capabilities = KittyHost(done, ENV).capabilities
        self.assertFalse(capabilities.holds_while_draft)
        self.assertFalse(capabilities.can_notify)

    def test_herdr_with_the_kitty_viewer_still_works(self):
        environ = {"SIDE_VIEWER": "kitty", "KITTY_LISTEN_ON": SOCKET}
        with mock.patch.dict(os.environ, environ, clear=True):
            viewer = backends.select_viewer(HerdrHost(done), done, environ)
        self.assertIsInstance(viewer, KittyViewer)
        self.assertFalse(viewer.own)


class SocketTests(unittest.TestCase):
    def test_the_explicit_socket_then_kittys_own_variable(self):
        both = {"SIDE_KITTY_SOCKET": "/a", "KITTY_LISTEN_ON": "unix:/b"}
        self.assertEqual(own_address(both), "unix:/a")
        self.assertEqual(own_address({"KITTY_LISTEN_ON": "unix:/b"}), "unix:/b")

    def test_else_the_socket_the_recommended_config_gives_this_kitty(self):
        environ = {"KITTY_PID": "41", "SIDE_KITTY_SOCKETS": "/run/k/kitty-*"}
        with mock.patch("side_shell.backends.kitty.is_socket") as is_socket:
            is_socket.side_effect = lambda path: path == "/run/k/kitty-41"
            self.assertEqual(own_address(environ), "unix:/run/k/kitty-41")
            # Another kitty's socket is never taken: its window ids are not these.
            with self.assertRaisesRegex(SideError, "no listen socket.*listen_on"):
                own_address({**environ, "KITTY_PID": "42"})

    def test_no_socket_is_an_error_only_when_one_is_needed(self):
        kitty = KittyHost(done, {"KITTY_WINDOW_ID": "1"})
        self.assertEqual(kitty.own_terminal(), "1")
        self.assertIsNone(kitty.lookup("side-1"))
        with self.assertRaisesRegex(SideError, "no listen socket"):
            kitty.start("side-1", ["zsh"], parent="1", cwd="/w")


class TerminalTests(unittest.TestCase):
    def test_the_agent_is_this_window_unless_a_side_shell_names_its_owner(self):
        self.assertEqual(host()[0].agent_terminal(), "1")
        side = KittyHost(done, {**ENV, "KITTY_WINDOW_ID": "4", "SIDE_OWNER": "1"})
        self.assertEqual(side.own_terminal(), "4")
        self.assertEqual(side.agent_terminal(), "1")
        with self.assertRaisesRegex(SideError, "inside a kitty window"):
            KittyHost(done, {}).agent_terminal()

    def test_each_kitty_keeps_its_own_spools(self):
        key = KittyHost(done, {**ENV, "KITTY_PUBLIC_KEY": "1:abc"}).state_key()
        assert key is not None
        self.assertRegex(key, r"^kitty-41-[0-9a-f]{12}$")
        # A later kitty that got the same pid has another key.
        other = KittyHost(done, {**ENV, "KITTY_PUBLIC_KEY": "1:def"}).state_key()
        self.assertNotEqual(other, key)
        self.assertEqual(KittyHost(done, ENV).state_key(), "kitty-41")
        self.assertIsNone(KittyHost(done, {}).state_key())


class StartTests(unittest.TestCase):
    def test_right_splits_the_agents_window_and_names_the_new_one(self):
        kitty_host, kitty = host()
        address = kitty_host.start(
            "side-1", ["zsh", "-i"], parent="1", cwd="/w", env={"A": "b c"}
        )
        self.assertEqual(address, "7")
        self.assertEqual(
            kitty.sent("launch"),
            [
                (
                    "--match", "window_id:1", "--next-to", "id:1", "--location=vsplit",
                    "--keep-focus", "--cwd", "/w", "--var", "side_name=side-1",
                    "--env=A=b c", "zsh", "-i",
                )
            ],
        )  # fmt: skip

    def test_tab_and_window(self):
        for place, where in (
            ("tab", ("--match", "window_id:1", "--type=tab")),
            ("window", ("--type=os-window",)),
        ):
            with self.subTest(place):
                kitty_host, kitty = host(Kitty(AGENT, layout="tall"))
                kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w", place=place)
                (launch,) = kitty.sent("launch")
                self.assertEqual(launch[: len(where)], where)

    def test_right_needs_the_splits_layout(self):
        kitty_host, kitty = host(Kitty(AGENT, layout="tall"))
        with self.assertRaisesRegex(SideError, "enabled_layouts splits"):
            kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w")
        self.assertEqual(kitty.sent("launch"), [])

    def test_down_splits_below_the_agents_window(self):
        kitty_host, kitty = host()
        kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w", place="down")
        (launch,) = kitty.sent("launch")
        self.assertEqual(
            launch[:5],
            ("--match", "window_id:1", "--next-to", "id:1", "--location=hsplit"),
        )

    def test_an_unknown_parent_or_a_failed_launch_is_an_error(self):
        kitty_host, kitty = host()
        with self.assertRaisesRegex(SideError, "no kitty window 9"):
            kitty_host.start("side-1", ["zsh"], parent="9", cwd="/w")
        kitty.launch = done("", 1, "Error: no such program\n")
        with self.assertRaisesRegex(SideError, "launch failed: Error: no such program"):
            kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w")

    def test_only_an_answer_from_kitty_is_a_refusal_that_started_nothing(self):
        kitty_host, kitty = host()
        kitty.launch = done("", 1, "Error: no such program\n")
        with self.assertRaises(backends.PlaceRefused):
            kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w")
        # The client was killed (SIGTERM): kitty may have made the window, so this is
        # not a refusal, and no other place is tried after it.
        kitty.launch = done("", -15, "")
        with self.assertRaisesRegex(SideError, "ended by signal 15") as caught:
            kitty_host.start("side-1", ["zsh"], parent="1", cwd="/w")
        self.assertNotIsInstance(caught.exception, backends.PlaceRefused)

    def test_kitty_not_answering_says_how_to_listen(self):
        kitty = Kitty()
        kitty.ls = done("", 1, UNREACHABLE)
        with self.assertRaisesRegex(SideError, "not answering.*--listen-on"):
            host(kitty)[0].start("side-1", ["zsh"], parent="1", cwd="/w")


class LookupTests(unittest.TestCase):
    def test_by_name_or_by_window_id(self):
        kitty_host, _ = host()
        for name in ("side-1", "4"):
            with self.subTest(name):
                found = kitty_host.lookup(name)
                assert found is not None
                self.assertEqual(found.address, "4")
                self.assertTrue(found.live)
                self.assertEqual(found.cwd, "/work")
                self.assertEqual(found.foreground_cwd, "/work/0")
                self.assertTrue(cli.is_recorder(found.foreground_argv))

    def test_a_closed_window_is_gone_and_no_answer_is_unknown(self):
        kitty_host, kitty = host()
        self.assertEqual(kitty_host.lookup("side-2"), cli.Terminal(None, False))
        kitty.ls = done("", 1, UNREACHABLE)
        self.assertIsNone(kitty_host.lookup("side-1"))

    def test_the_oldest_process_in_front_is_the_program(self):
        claude = window(1, ["claude"], ["bash", "-c", "make"], ["make"])
        kitty_host, _ = host(Kitty(claude))
        self.assertEqual(kitty_host.foreground_argv("1"), ("claude",))
        later = window(1, ["bash", "-c", "make"], ["claude"])
        for process, pid in zip(later["foreground_processes"], (300, 200)):
            process["pid"] = pid
        self.assertEqual(host(Kitty(later))[0].foreground_argv("1"), ("claude",))

    def test_a_shell_in_front_stops_typing_and_nothing_known_does_not(self):
        shell = window(1, ["-zsh"])
        kitty_host, _ = host(Kitty(shell))
        why = cli.not_typed_because(kitty_host, "1")
        self.assertEqual(why, "zsh is in front in 1, not Claude")
        # kitty lists no process: unknown, so it is typed as before.
        self.assertIsNone(cli.not_typed_because(host(Kitty(window(1)))[0], "1"))
        self.assertIsNone(cli.not_typed_because(host(Kitty(AGENT))[0], "1"))


class ReadTests(unittest.TestCase):
    def test_all_the_screen_or_the_screen_with_lines_above_it(self):
        kitty_host, kitty = host()
        # Wrap markers split a long line into the rows the screen shows.
        self.assertEqual(kitty_host.read("side-1"), "h1\nh2\nh3\na\nb\nc\n")
        self.assertEqual(kitty_host.read("side-1", 0), "a\nb\nc\n")
        self.assertEqual(kitty_host.read("side-1", 2), "h2\nh3\na\nb\nc\n")
        texts = kitty.sent("get-text")
        self.assertIn(
            ("--match", "id:4", "--extent", "all", "--add-wrap-markers"), texts
        )

    def test_a_failed_read_says_where_it_must_run(self):
        kitty = Kitty(AGENT, SHELL)
        kitty.text = {}

        def failing(*argv: str):
            if argv[4] == "get-text":
                return done("", 1, "Error: refused")
            return kitty(*argv)

        with self.assertRaisesRegex(SideError, "get-text side-1 failed.*outside"):
            KittyHost(failing, ENV).read("side-1")
        with self.assertRaisesRegex(SideError, "no kitty window named side-9"):
            host()[0].read("side-9")


class SendTests(unittest.TestCase):
    def test_text_as_it_is_then_enter_on_its_own(self):
        kitty_host, kitty = host()
        kitty_host.send("side-1", r"-n a\nb")
        self.assertEqual(
            kitty.sent("send-text"),
            [
                ("--match", "id:4", "--", "-n a\\\\nb"),
                ("--match", "id:4", "--", "\\r"),
            ],
        )

    def test_nothing_is_typed_where_no_window_has_the_name(self):
        # send-text succeeds when no window matches: the window is looked up first.
        kitty_host, kitty = host()
        with self.assertRaisesRegex(SideError, "no kitty window named 9"):
            kitty_host.send("9", "ls")
        self.assertEqual(kitty.sent("send-text"), [])

    def fake_kitty(self, tmp: str) -> Path:
        """A `kitty` that logs its arguments, one call to a line, line breaks as `~`.

        `ls` fails for window 9, as kitty does where no window has the id.
        """
        log = Path(tmp, "calls")
        fake = Path(tmp, "kitty")
        fake.write_text(
            "#!/bin/sh\n"
            f'for a; do printf "%s|" "$a" | tr "\\n" "~"; done >> {log}\n'
            f"echo >> {log}\n"
            '[ "$4" = ls ] && [ "$6" = id:9 ] && '
            '{ echo "No matching windows for expression: id:9" >&2; exit 1; }\n'
            "exit 0\n"
        )
        fake.chmod(0o755)
        return log

    def tell(self, tmp: str, target: str, text: str) -> subprocess.CompletedProcess:
        argv = host()[0].tell_argv(target, text)
        environ = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"}
        return subprocess.run(argv, env=environ, capture_output=True, text=True)

    def test_tell_types_the_text_then_enter(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = self.fake_kitty(tmp)
            text = 'it\'s "a" \\n; $x `y`'
            asked = f"@|--to|{SOCKET}|ls|--match|id:1|"
            head = f"@|--to|{SOCKET}|send-text|--match|id:1|--|"
            # Each backslash doubled: kitty reads escapes in the text. A line break is
            # typed as it is, a new line in the input box, as on tmux.
            for text, typed in (
                (text, text.replace("\\", "\\\\")),
                ("one\ntwo", "one~two"),
                ("", None),
            ):
                with self.subTest(text):
                    log.write_text("")
                    self.assertEqual(self.tell(tmp, "1", text).returncode, 0)
                    wanted = [asked] + ([head + typed + "|"] if typed else [])
                    wanted.append(head + "\\r|")
                    self.assertEqual(log.read_text().splitlines(), wanted)

    def test_tell_fails_and_types_nothing_where_the_window_is_gone(self):
        # send-text succeeds when no window matches, so the note would count as
        # delivered and leave the spool.
        with tempfile.TemporaryDirectory() as tmp:
            log = self.fake_kitty(tmp)
            result = self.tell(tmp, "9", "closing note")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("No matching windows", result.stderr)
            self.assertNotIn("send-text", log.read_text())


class ViewerTests(unittest.TestCase):
    def viewer(self, kitty: Kitty | None = None) -> tuple[KittyViewer, Kitty]:
        kitty_host, kitty = host(kitty)
        return KittyViewer(kitty_host, kitty), kitty

    def test_it_finds_and_focuses_the_hosts_window(self):
        view, kitty = self.viewer()
        self.assertTrue(view.own)
        self.assertEqual(view.find_pane("4"), "4")
        self.assertIsNone(view.find_pane("9"))
        view.focus("4")
        self.assertEqual(kitty.sent("focus-window"), [("--match", "id:4")])

    def test_show_only_says_whether_the_window_is_there(self):
        view, kitty = self.viewer()
        self.assertTrue(view.show("4", "window"))
        self.assertFalse(view.show("9", "tab"))
        self.assertEqual(kitty.sent("launch"), [])
        self.assertIn("window", view.places)

    def test_no_window_when_kitty_does_not_answer(self):
        kitty = Kitty()
        kitty.ls = done("", 1, UNREACHABLE)
        view, _ = self.viewer(kitty)
        self.assertTrue(view.no_window())
        self.assertIn(SOCKET, view.no_window_note())


class OpenTests(unittest.TestCase):
    """`side` in a kitty window, against the fake: digest only, and --window."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        environ = {
            **ENV,
            **NO_CONFIG,
            "XDG_RUNTIME_DIR": tmp.name,
            "TERM": "xterm-kitty",
        }
        patcher = mock.patch.dict(os.environ, environ, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def open(self, layout: str = "splits", **kwargs) -> Kitty:
        enabled = (layout, "splits")
        kitty = Kitty(AGENT, layout=layout, enabled=enabled)

        def answer(*argv: str):
            result = kitty(*argv)
            if argv[4] == "launch":
                shell = window(7, side_name="side-1")
                kitty.ls = done(
                    json.dumps(listing(AGENT, shell, layout=layout, enabled=enabled))
                )
            return result

        with (
            mock.patch.object(cli, "run", answer),
            mock.patch.object(cli, "ATTACH_DELAY_SECONDS", 0),
            contextlib.redirect_stdout(io.StringIO()) as printed,
        ):
            cli.open_shell(**kwargs)
        self.printed = printed.getvalue()
        return kitty

    def test_a_shell_opens_in_each_place_and_is_focused(self):
        for place, words in (
            ("right", "to the right"),
            ("down", "below"),
            ("tab", "in a new tab"),
            ("window", "in a new window"),
        ):
            with self.subTest(place):
                kitty = self.open(place=place)
                self.assertEqual(
                    self.printed, f"side shell 1 (7) opened {words} in kitty.\n"
                )
                (launch,) = kitty.sent("launch")
                self.assertIn("SIDE_HOST=kitty", " ".join(launch))
                self.assertIn("--env=SIDE_OWNER=1", launch)
                self.assertEqual(kitty.sent("focus-window"), [("--match", "id:7")])

    def test_in_a_layout_that_cannot_split_a_tab_opens_and_both_splits_are_named(
        self,
    ):
        kitty = self.open(layout="tall")
        (launch,) = kitty.sent("launch")
        self.assertEqual(launch[:3], ("--match", "window_id:1", "--type=tab"))
        self.assertEqual(
            self.printed,
            "right and down not possible here (kitty layout tall).\n"
            f"To split, run: kitty @ --to {SOCKET} goto-layout --match window_id:1"
            " splits\n"
            "side shell 1 (7) opened in a new tab in kitty.\n",
        )
        # The layout is the person's: `side` never switches it.
        self.assertEqual(kitty.sent("goto-layout"), [])

    def test_a_split_demanded_in_that_layout_is_refused_and_nothing_starts(self):
        for place in ("right", "down"):
            with self.subTest(place):
                with self.assertRaisesRegex(
                    SideError,
                    rf"^--{place} not possible here \(kitty layout tall\)\. To split,"
                    rf" run: kitty @ --to {SOCKET} goto-layout --match window_id:1"
                    " splits$",
                ):
                    kitty = self.open(layout="tall", place=place)
        kitty = Kitty(AGENT, layout="tall", enabled=("tall", "splits"))
        with (
            mock.patch.object(cli, "run", kitty),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SideError),
        ):
            cli.open_shell(place="down")
        self.assertEqual(kitty.sent("launch"), [])

    def test_a_preferred_place_comes_first(self):
        settings = config.Settings(preferred_place=("tab",))
        with mock.patch.object(cli.config, "load", lambda *_: settings):
            kitty = self.open()
        (launch,) = kitty.sent("launch")
        self.assertIn("--type=tab", launch)
        self.assertEqual(
            self.printed, "side shell 1 (7) opened in a new tab in kitty.\n"
        )

    def test_notes_wait_for_the_digest_unless_pushed(self):
        self.assertFalse(cli.delivers_now(KittyHost(done, ENV)))
        with mock.patch.dict(os.environ, {"SIDE_PUSH": "1"}):
            self.assertTrue(cli.delivers_now(KittyHost(done, ENV)))


class WindowPlaceTests(unittest.TestCase):
    """--window is kitty's (and a plain terminal window's, see test_side_terminal);
    elsewhere it is refused before anything starts."""

    def test_herdr_and_tmux_refuse_it_in_one_line(self):
        for environ in (
            {"HC_TERMINAL_ID": "t2"},
            {"TMUX_PANE": "%1", "TERM": "tmux-256color"},
        ):
            with self.subTest(environ):
                calls: list[tuple[str, ...]] = []

                def answer(*argv: str):
                    calls.append(argv)
                    return done(json.dumps({"spaces": []}))

                with (
                    tempfile.TemporaryDirectory() as tmp,
                    mock.patch.dict(
                        os.environ,
                        {**environ, **NO_CONFIG, "XDG_RUNTIME_DIR": tmp},
                        clear=True,
                    ),
                    mock.patch.object(cli, "run", answer),
                    mock.patch.object(cli.sys, "argv", ["side", "--window"]),
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    self.assertEqual(cli.main(), 1)
                message = err.getvalue()
                self.assertEqual(message.count("\n"), 1, message)
                self.assertRegex(
                    message,
                    r"^side: --window not possible here \((the Herdr app|tmux) cannot"
                    r" open a new OS window\)\.\n$",
                )
                started = [c for c in calls if c[:2] in (("hc", "run"),)]
                self.assertEqual(started, [])
                self.assertFalse(
                    any(c[0] == "tmux" and c[1] == "split-window" for c in calls)
                )

    def test_fork_refuses_it_before_the_session_starts(self):
        with (
            mock.patch.object(cli, "owner", lambda: "%1"),
            mock.patch.object(
                cli, "read_session", lambda t: {"session_id": "s", "cwd": "/w"}
            ),
            mock.patch.object(cli, "current_host", lambda: TmuxHost(done)),
            mock.patch.object(cli, "live_address", lambda name: None),
            mock.patch.dict(os.environ, {"TMUX_PANE": "%1", **NO_CONFIG}, clear=True),
        ):
            with self.assertRaisesRegex(SideError, "^--window not possible here"):
                cli.fork(None, [], "window")

    def test_tab_and_window_together_is_an_error(self):
        for argv in (
            ["side", "--tab", "--window"],
            ["side", "fork", "--tab", "--window"],
        ):
            with (
                self.subTest(argv),
                mock.patch.object(cli.sys, "argv", argv),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(cli.main(), 2)

    def test_the_kitty_viewer_of_another_host_opens_an_os_window(self):
        calls: list[tuple[str, ...]] = []

        def answer(*argv: str):
            calls.append(argv)
            return done(json.dumps(listing()) if argv[4] == "ls" else "")

        view = KittyViewer(HerdrHost(done), answer, {"KITTY_LISTEN_ON": SOCKET})
        view.show("t9", "window")
        (launch,) = [call for call in calls if call[4] == "launch"]
        self.assertEqual(launch[5], "--type=os-window")


if __name__ == "__main__":
    unittest.main()
