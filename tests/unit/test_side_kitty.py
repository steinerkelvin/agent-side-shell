"""The kitty Viewer: argv it builds, how it finds windows in `kitty @ ls`, its errors."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from side_shell import backends
from side_shell.backends import SideError
from side_shell.backends import kitty as kitty_backend
from side_shell.backends.herdr import HerdrHost, HerdrViewer
from side_shell.backends.kitty import (
    KittyViewer,
    listen_address,
    live_sockets,
    same_command,
    socket_pattern,
)
from side_shell.backends.tmux import TmuxHost

SOCKET = "unix:/run/user/1000/kitty-77"
ENV = {"KITTY_LISTEN_ON": SOCKET}
UNREACHABLE = f"Error: Failed to connect to {SOCKET} with error: no such file\n"


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


# The real ones, for the tests of them: the rest of this module runs with one server
# that every window is on (see setUpModule).
CORE_MARK = kitty_backend.core_mark
ON_CORE = kitty_backend.on_core


def setUpModule():
    for name, stand_in in (
        ("core_mark", lambda core: "core"),
        ("on_core", lambda pid, core: True),
    ):
        patcher = mock.patch.object(kitty_backend, name, stand_in)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def window(id: int, cmdline: list[str], **user_vars: str) -> dict:
    if "side_address" in user_vars:
        user_vars.setdefault("side_core", "core")
    return {"id": id, "cmdline": cmdline, "user_vars": user_vars, "is_active": False}


def listing(
    *tabs: list[dict],
    layout: str = "splits",
    enabled: tuple[str, ...] = ("splits",),
    focused: bool = True,
) -> str:
    """`kitty @ ls` output (the parts used) with one OS window and these tabs."""
    return json.dumps(
        [
            {
                "id": 1,
                "is_active": True,
                "is_focused": focused,
                "tabs": [
                    {
                        "id": n,
                        "is_active": n == len(tabs),
                        "layout": layout,
                        "enabled_layouts": list(enabled),
                        "windows": windows,
                    }
                    for n, windows in enumerate(tabs, 1)
                ],
            }
        ]
    )


# An agent's own window (opened by hand), a side shell's, and a tab's.
SAMPLE = listing(
    [
        window(1, ["/usr/bin/hc", "attach", "t1"]),
        window(2, ["/usr/bin/hc", "attach", "t7"], side_address="t7"),
    ],
    [window(3, ["/usr/bin/hc", "attach", "t8"], side_address="t8")],
)


class Kitty:
    """A runner that answers `kitty @` calls, recording each one."""

    def __init__(self, ls: subprocess.CompletedProcess[str] | None = None):
        self.ls = ls or done(SAMPLE)
        self.calls: list[tuple[str, ...]] = []
        self.launch = done("4\n")

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        assert argv[:4] == ("kitty", "@", "--to", SOCKET), argv
        match argv[4]:
            case "ls":
                return self.ls
            case "launch":
                return self.launch
            case _:
                return done()

    def sent(self, name: str) -> list[tuple[str, ...]]:
        return [call[4:] for call in self.calls if call[4] == name]


def viewer(kitty: Kitty | None = None, host=None) -> tuple[KittyViewer, Kitty]:
    kitty = kitty or Kitty()
    return KittyViewer(host or HerdrHost(done), kitty, ENV), kitty


class SocketTests(unittest.TestCase):
    def test_the_socket_is_the_explicit_one_else_kittys_own(self):
        both = {"SIDE_KITTY_SOCKET": "unix:/a", "KITTY_LISTEN_ON": "unix:/b"}
        self.assertEqual(listen_address(both), "unix:/a")
        self.assertEqual(listen_address({"KITTY_LISTEN_ON": "unix:/b"}), "unix:/b")
        self.assertEqual(
            listen_address({"KITTY_LISTEN_ON": "tcp:127.0.0.1:9"}), "tcp:127.0.0.1:9"
        )
        self.assertEqual(listen_address({"KITTY_LISTEN_ON": "/tmp/k"}), "unix:/tmp/k")

    def test_no_socket_is_an_error_that_says_how_to_get_one(self):
        with self.assertRaisesRegex(SideError, "no listen socket.*listen_on"):
            listen_address({"KITTY_LISTEN_ON": ""})

    def test_the_shell_is_given_the_socket(self):
        view, _ = viewer()
        self.assertEqual(
            view.shell_env(),
            {"KITTY_LISTEN_ON": SOCKET, "SIDE_KITTY_SOCKET": SOCKET},
        )


class NoAttachHost(HerdrHost):
    name = "bare"

    def attach_argv(self, address: str) -> list[str]:
        raise NotImplementedError("no attach command")


class EmptyAttachHost(HerdrHost):
    name = "empty"

    def attach_argv(self, address: str) -> list[str]:
        return []


class HostTests(unittest.TestCase):
    def test_a_host_with_no_usable_attach_command_is_refused(self):
        with self.assertRaisesRegex(SideError, "needs a host with an attach command"):
            viewer(host=NoAttachHost(done))
        with self.assertRaisesRegex(SideError, "empty host has no attach command"):
            viewer(host=EmptyAttachHost(done))

    def test_it_runs_the_hosts_own_attach_command(self):
        view, kitty = viewer()
        view.show("t9", "tab")
        self.assertEqual(kitty.sent("launch")[0][-3:], ("hc", "attach", "t9"))


class EnvironmentTests(unittest.TestCase):
    """The window starts with kitty's environment: what picks the core goes with it."""

    def test_herdr_names_what_picks_its_core_that_is_set(self):
        environ = {"HC_SESSION": "work", "XDG_RUNTIME_DIR": "/run/u", "HC_SOCKET": "",
                   "PATH": "/bin", "HOME": "/home/u"}  # fmt: skip
        self.assertEqual(
            HerdrHost(done).attach_env(environ),
            {"HC_SESSION": "work", "HC_SOCKET": None, "XDG_RUNTIME_DIR": "/run/u"},
        )

    def test_a_selector_kitty_has_and_side_lacks_is_removed_from_the_window(self):
        kitty = Kitty()
        view = KittyViewer(HerdrHost(done), kitty, {**ENV, "HC_SESSION": "work"})
        view.show("t9", "tab")
        (launch,) = kitty.sent("launch")
        self.assertIn("--env=HC_SESSION=work", launch)
        # No value: kitty drops the variable, so a socket it inherited is not used.
        self.assertIn("--env=HC_SOCKET", launch)

    def test_the_launch_carries_it(self):
        kitty = Kitty()
        environ = {**ENV, "HC_SESSION": "work", "HC_SOCKET": "/run/u/hc.sock"}
        view = KittyViewer(HerdrHost(done), kitty, environ)
        view.show("t9", "tab")
        (launch,) = kitty.sent("launch")
        self.assertIn("--env=HC_SESSION=work", launch)
        self.assertIn("--env=HC_SOCKET=/run/u/hc.sock", launch)
        # Options, then the command: kitty takes the first word after them as the program.
        self.assertEqual(launch[-3:], ("hc", "attach", "t9"))


class FindTests(unittest.TestCase):
    def test_a_window_is_found_by_its_variable(self):
        view, _ = viewer()
        self.assertEqual(view.find_pane("t7"), "2")
        self.assertEqual(view.find_pane("t8"), "3")

    def test_a_window_opened_by_hand_is_found_by_its_command_line(self):
        view, _ = viewer()
        # kitty records the program by its full path; the host's argv has `hc` alone.
        self.assertEqual(view.find_pane("t1"), "1")

    def test_a_terminal_with_no_window_is_not_found(self):
        view, _ = viewer()
        self.assertIsNone(view.find_pane("t99"))

    def test_the_variable_wins_over_a_command_line(self):
        ls = listing(
            [
                window(5, ["hc", "attach", "t7"]),
                window(6, ["sh", "-c", "x"], side_address="t7"),
            ]
        )
        view, _ = viewer(Kitty(done(ls)))
        self.assertEqual(view.find_pane("t7"), "6")

    def test_a_command_line_must_match_whole(self):
        self.assertTrue(
            same_command(["/bin/hc", "attach", "t1"], ["hc", "attach", "t1"])
        )
        self.assertFalse(
            same_command(["/bin/hc", "attach", "t1", "x"], ["hc", "attach", "t1"])
        )
        self.assertFalse(
            same_command(["/bin/hc", "attach", "t10"], ["hc", "attach", "t1"])
        )
        self.assertFalse(
            same_command(["/bin/sh", "attach", "t1"], ["hc", "attach", "t1"])
        )
        self.assertFalse(same_command([], ["hc", "attach", "t1"]))

    def test_nothing_is_found_when_kitty_does_not_answer(self):
        view, _ = viewer(Kitty(done("", 1, UNREACHABLE)))
        self.assertIsNone(view.find_pane("t7"))

    def test_focus_asks_kitty_for_that_window_only(self):
        view, kitty = viewer()
        view.focus("t8")
        self.assertEqual(
            kitty.sent("focus-window"), [("focus-window", "--match", "id:3")]
        )
        view.focus("t99")
        self.assertEqual(len(kitty.sent("focus-window")), 1)


class ShowTests(unittest.TestCase):
    def test_right_is_a_vertical_split_that_carries_the_address(self):
        view, kitty = viewer()
        self.assertTrue(view.show("t9", "right"))
        self.assertEqual(
            kitty.sent("launch"),
            [
                (
                    "launch",
                    "--location=vsplit",
                    "--var",
                    "side_address=t9",
                    "--var",
                    "side_core=core",
                    "--env=HC_SESSION",
                    "--env=HC_SOCKET",
                    "hc",
                    "attach",
                    "t9",
                )
            ],
        )

    def test_tab_is_a_new_tab_even_without_the_splits_layout(self):
        view, kitty = viewer(Kitty(done(listing([], layout="tall", enabled=("tall",)))))
        self.assertTrue(view.show("t9", "tab"))
        self.assertEqual(
            kitty.sent("launch"),
            [
                (
                    "launch",
                    "--type=tab",
                    "--var",
                    "side_address=t9",
                    "--var",
                    "side_core=core",
                    "--env=HC_SESSION",
                    "--env=HC_SOCKET",
                    "hc",
                    "attach",
                    "t9",
                )
            ],
        )

    def test_splits_may_come_with_options_and_after_other_layouts(self):
        ls = listing([], enabled=("tall", "splits:split_axis=vertical"))
        view, kitty = viewer(Kitty(done(ls)))
        self.assertTrue(view.show("t9", "right"))

    def test_the_tab_checked_is_the_active_one_of_the_focused_window(self):
        other = {"id": 2, "is_active": True, "is_focused": False, "tabs": [
            {"id": 9, "is_active": True, "layout": "tall", "enabled_layouts": ["tall"]}
        ]}  # fmt: skip
        ls = json.dumps([*json.loads(listing([])), other])
        view, _ = viewer(Kitty(done(ls)))
        self.assertTrue(view.show("t9", "right"))

    def test_splits_not_enabled_says_which_setting_to_add(self):
        view, kitty = viewer(Kitty(done(listing([], layout="tall", enabled=("tall",)))))
        with self.assertRaisesRegex(
            SideError,
            r"^right not possible here \(kitty has no splits layout enabled\)\. "
            r"To split, add `enabled_layouts splits,\*` to kitty\.conf\.$",
        ):
            view.show("t9", "right")
        self.assertEqual(kitty.sent("launch"), [])

    def test_splits_enabled_but_not_current_says_how_to_switch(self):
        ls = listing([], layout="tall", enabled=("tall", "splits"))
        view, kitty = viewer(Kitty(done(ls)))
        for place in ("right", "down"):
            with self.assertRaisesRegex(
                SideError,
                rf"^{place} not possible here \(kitty layout tall\)\. To split, run: "
                f"kitty @ --to {SOCKET} goto-layout splits$",
            ):
                view.show("t9", place)  # type: ignore[arg-type]
        self.assertEqual(kitty.sent("launch"), [])

    def test_the_layout_is_a_problem_for_a_split_only_and_never_switched(self):
        ls = listing([], layout="tall", enabled=("tall", "splits"))
        view, kitty = viewer(Kitty(done(ls)))
        for place in ("right", "down"):
            problem = view.place_problem(place)  # type: ignore[arg-type]
            assert problem is not None
            self.assertEqual(problem.reason, "kitty layout tall")
            self.assertEqual(
                problem.hint, f"To split, run: kitty @ --to {SOCKET} goto-layout splits"
            )
        self.assertIsNone(view.place_problem("tab"))
        self.assertIsNone(view.place_problem("window"))
        self.assertFalse([c for c in kitty.calls if "goto-layout" in c])
        splits = viewer(Kitty(done(listing([]))))[0]
        self.assertIsNone(splits.place_problem("down"))

    def test_down_splits_below(self):
        view, kitty = viewer()
        self.assertTrue(view.show("t9", "down"))
        (launch,) = kitty.sent("launch")
        self.assertIn("--location=hsplit", launch)
        self.assertEqual(view.opened("down"), "below in kitty")

    def test_remote_control_refused_says_which_setting_to_change(self):
        refused = done("", 1, "Error: Remote control is disabled\n")
        view, _ = viewer(Kitty(refused))
        with self.assertRaisesRegex(SideError, "allow_remote_control socket-only"):
            view.show("t9", "tab")

    def test_no_kitty_on_the_socket_says_how_to_start_one_listening(self):
        view, _ = viewer(Kitty(done("", 1, UNREACHABLE)))
        with self.assertRaisesRegex(SideError, "not answering.*--listen-on"):
            view.show("t9", "tab")

    def test_a_failed_launch_is_an_error_with_kittys_words(self):
        kitty = Kitty()
        kitty.launch = done("", 1, "Error: no such program\n")
        view, _ = viewer(kitty)
        with self.assertRaisesRegex(SideError, "launch failed: Error: no such program"):
            view.show("t9", "tab")

    def test_kitty_missing_is_an_error(self):
        def missing(*argv: str):
            raise FileNotFoundError("kitty")

        view = KittyViewer(HerdrHost(done), missing, ENV)
        with self.assertRaisesRegex(SideError, "cannot run kitty"):
            view.show("t9", "tab")


class WindowTests(unittest.TestCase):
    def test_no_window_is_true_only_when_nothing_answers(self):
        self.assertFalse(viewer()[0].no_window())
        self.assertTrue(viewer(Kitty(done("", 1, UNREACHABLE)))[0].no_window())
        # kitty answered, and refused: there is a window; `show` says what to change.
        self.assertFalse(viewer(Kitty(done("", 1, "Error: disabled\n")))[0].no_window())

    def test_the_note_names_the_socket(self):
        note = viewer()[0].no_window_note()
        self.assertEqual(note, f"kitty is not answering on {SOCKET}.")


class Herdr:
    """A runner for the Herdr viewer: `herdr-app ls` says whether a window exists; one
    that does shows the agent's terminal, t2."""

    def __init__(self, window: bool):
        self.window = window
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if self.window:
            terminals = [{"terminal": "t2", "pane": "p1"}]
            return done(json.dumps({"spaces": [{"tabs": [{"terminals": terminals}]}]}))
        return done("", 1, "no Herdr window")


class SelectionTests(unittest.TestCase):
    def select(self, environ: dict[str, str], window: bool):
        runner = Herdr(window)
        environ = {"HC_TERMINAL_ID": "t2", **environ}
        with mock.patch.dict(os.environ, environ, clear=True):
            host = HerdrHost(runner)
            return backends.select_viewer(host, runner, environ), runner

    def test_it_is_chosen_by_name(self):
        for window in (True, False):
            with self.subTest(window=window):
                view, runner = self.select({"SIDE_VIEWER": "kitty", **ENV}, window)
                self.assertIsInstance(view, KittyViewer)
                # Asked for by name: nothing is asked of Herdr first.
                self.assertEqual(runner.calls, [])

    def test_it_is_chosen_when_herdr_has_no_window_and_kitty_listens(self):
        view, runner = self.select(ENV, window=False)
        self.assertIsInstance(view, KittyViewer)
        self.assertIn(("herdr-app", "ls"), runner.calls)
        view, _ = self.select({"SIDE_KITTY_SOCKET": "unix:/s"}, window=False)
        self.assertIsInstance(view, KittyViewer)

    def test_herdr_app_users_see_no_change(self):
        # A Herdr window exists: kitty's variable changes nothing.
        view, _ = self.select(ENV, window=True)
        self.assertIsInstance(view, HerdrViewer)
        # No kitty variable and no app window: Herdr's own, which has none.
        view, runner = self.select({}, window=False)
        self.assertIsInstance(view, HerdrViewer)
        self.assertTrue(view.no_window())

    def test_a_host_kitty_cannot_use_leaves_the_hosts_own_viewer(self):
        class NoAttach(HerdrHost):
            def attach_argv(self, address: str) -> list[str]:
                return []

        runner = Herdr(window=False)
        with mock.patch.dict(os.environ, ENV, clear=True):
            host = NoAttach(runner)
            view = backends.select_viewer(host, runner, ENV)
        self.assertIsInstance(view, HerdrViewer)
        with mock.patch.dict(os.environ, ENV, clear=True):
            with self.assertRaisesRegex(SideError, "no attach command"):
                backends.select_viewer(host, runner, {"SIDE_VIEWER": "kitty"})


def os_windows(*windows: dict, focused: bool = True) -> list[dict]:
    """One OS window with one tab holding these windows; both focused or not."""
    return [
        {
            "id": 1,
            "is_focused": focused,
            "is_active": True,
            "tabs": [
                {"id": 1, "is_focused": focused, "is_active": True, "windows": windows}
            ],
        }
    ]


def shown(id: int, cmdline: list[str], focused: bool = False, **user_vars) -> dict:
    return {**window(id, cmdline, **user_vars), "is_focused": focused}


class Screens:
    """`herdr-app ls`, and `kitty @ ls` on each socket: what each shows."""

    def __init__(self, app: bool | None, kitties: dict[str, list[dict] | None]):
        # app: True shows t2, False has a window without it, None has no window.
        self.app = app
        self.kitties = kitties
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[0] == "herdr-app":
            if self.app is None:
                return done("", 1, "no Herdr window")
            terminals = [{"terminal": "t2", "pane": "p1"}] if self.app else []
            return done(json.dumps({"spaces": [{"tabs": [{"terminals": terminals}]}]}))
        socket = argv[3]
        listing = self.kitties.get(socket)
        if listing is None:
            return done("", 1, f"Error: Failed to connect to {socket}: refused\n")
        return done(json.dumps(listing))

    def asked(self, program: str) -> int:
        return sum(call[0] == program for call in self.calls)


AGENT_HC = ["/usr/bin/hc", "attach", "t2"]


class ViewerChoiceTests(unittest.TestCase):
    """Under Herdr: the Viewer that shows the agent's terminal is the one used."""

    def choose(
        self,
        screens: Screens,
        sockets: list[str],
        environ: dict[str, str] | None = None,
    ):
        environ = {"HC_TERMINAL_ID": "t2", **(environ or {})}
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch(
                "side_shell.backends.kitty.live_sockets", return_value=sockets
            ) as found,
        ):
            view = backends.select_viewer(HerdrHost(screens), screens, environ)
        self.searched = found.call_count
        return view

    def test_kitty_alone_shows_it_and_is_used_on_its_own_socket(self):
        screens = Screens(False, {"unix:/k/kitty-2": os_windows(shown(3, AGENT_HC))})
        view = self.choose(screens, ["/k/kitty-1", "/k/kitty-2"])
        self.assertIsInstance(view, KittyViewer)
        self.assertEqual(view.socket, "unix:/k/kitty-2")
        # The side shell is handed the socket where the window was found.
        self.assertEqual(view.shell_env()["KITTY_LISTEN_ON"], "unix:/k/kitty-2")

    def test_the_app_alone_shows_it(self):
        screens = Screens(True, {"unix:/k/kitty-1": os_windows(shown(3, ["zsh"]))})
        self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), HerdrViewer)

    def test_both_show_it_kitty_only_with_the_focus(self):
        for focused, kind in ((True, KittyViewer), (False, HerdrViewer)):
            with self.subTest(focused=focused):
                listing = os_windows(shown(3, AGENT_HC, focused=focused))
                screens = Screens(True, {"unix:/k/kitty-1": listing})
                self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), kind)

    def test_a_focused_window_needs_its_tab_and_os_window_focused_too(self):
        listing = os_windows(shown(3, AGENT_HC, focused=True), focused=False)
        screens = Screens(True, {"unix:/k/kitty-1": listing})
        self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), HerdrViewer)

    def test_of_two_kittys_the_focused_one(self):
        screens = Screens(
            False,
            {
                "unix:/k/kitty-1": os_windows(shown(3, AGENT_HC), focused=False),
                "unix:/k/kitty-2": os_windows(shown(5, AGENT_HC, focused=True)),
            },
        )
        view = self.choose(screens, ["/k/kitty-1", "/k/kitty-2"])
        self.assertEqual(view.socket, "unix:/k/kitty-2")

    def test_neither_shows_it_as_before(self):
        screens = Screens(False, {"unix:/k/kitty-1": os_windows(shown(3, ["zsh"]))})
        self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), HerdrViewer)
        # No app window, and kitty's variable set: kitty, as before.
        screens = Screens(None, {SOCKET: os_windows(shown(3, ["zsh"]))})
        view = self.choose(screens, [], ENV)
        self.assertIsInstance(view, KittyViewer)
        self.assertEqual(view.socket, SOCKET)

    def test_a_dead_socket_is_skipped_quietly(self):
        # Gone between the search and the call: kitty cannot connect.
        screens = Screens(
            False,
            {"unix:/k/kitty-2": os_windows(shown(3, AGENT_HC))},
        )
        view = self.choose(screens, ["/k/kitty-1", "/k/kitty-2"])
        self.assertEqual(view.socket, "unix:/k/kitty-2")
        self.assertEqual(screens.asked("kitty"), 2)

    def test_a_kitty_refusing_remote_control_is_skipped(self):
        class Refusing(Screens):
            def __call__(self, *argv: str):
                if argv[0] == "kitty" and argv[3] == "unix:/k/kitty-1":
                    self.calls.append(argv)
                    return done("", 1, "Error: Remote control is disabled\n")
                return super().__call__(*argv)

        screens = Refusing(False, {"unix:/k/kitty-2": os_windows(shown(3, AGENT_HC))})
        view = self.choose(screens, ["/k/kitty-1", "/k/kitty-2"])
        self.assertEqual(view.socket, "unix:/k/kitty-2")

    def test_the_socket_in_the_environment_is_the_only_one_asked(self):
        screens = Screens(False, {SOCKET: os_windows(shown(3, AGENT_HC))})
        view = self.choose(screens, ["/k/kitty-1"], ENV)
        self.assertEqual(view.socket, SOCKET)
        self.assertEqual(self.searched, 0)
        self.assertEqual(screens.asked("kitty"), 1)

    def test_a_window_side_opened_or_one_typing_the_command_shows_it(self):
        typed = {**shown(4, ["/bin/zsh"]), "foreground_processes": [
            {"pid": 9, "cmdline": ["hc", "attach", "t2"], "cwd": "/"}
        ]}  # fmt: skip
        for match in (shown(3, ["hc", "attach", "t9"], side_address="t2"), typed):
            with self.subTest(match["id"]):
                screens = Screens(False, {"unix:/k/kitty-1": os_windows(match)})
                self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), KittyViewer)

    def test_a_bare_attach_names_no_terminal_and_is_not_taken(self):
        bare = os_windows(shown(3, ["hc", "attach"]))
        screens = Screens(False, {"unix:/k/kitty-1": bare})
        self.assertIsInstance(self.choose(screens, ["/k/kitty-1"]), HerdrViewer)

    def test_no_kitty_anywhere_asks_only_the_app(self):
        screens = Screens(True, {})
        self.assertIsInstance(self.choose(screens, []), HerdrViewer)
        self.assertEqual(screens.calls, [("herdr-app", "ls")])

    def test_an_app_that_does_not_show_it_counts_as_no_window(self):
        # Its window shows other terminals: kitty's variable then offers kitty.
        screens = Screens(False, {})
        view = self.choose(screens, [], ENV)
        self.assertIsInstance(view, KittyViewer)
        # With nothing else on offer: the app, as having no window.
        view = self.choose(Screens(False, {}), [])
        self.assertIsInstance(view, HerdrViewer)
        self.assertTrue(view.no_window())
        self.assertEqual(
            view.no_window_note(), "The Herdr app does not show the agent's terminal."
        )

    def test_other_hosts_never_look_for_kitty(self):
        environ = {"TMUX_PANE": "%1"}
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch("side_shell.backends.kitty.live_sockets") as found,
        ):
            backends.select_viewer(TmuxHost(done), done, environ)
        found.assert_not_called()

    def test_the_search_skips_what_is_not_a_socket(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "kitty-1").write_text("")
            Path(tmp, "kitty-2").mkdir()
            self.assertEqual(live_sockets(f"{tmp}/kitty-*"), [])
            self.assertEqual(live_sockets(f"{tmp}/none-*"), [])

    def test_the_place_looked_in_can_be_named(self):
        self.assertEqual(socket_pattern({}), kitty_backend.SOCKET_PATTERN)
        self.assertEqual(socket_pattern({"SIDE_KITTY_SOCKETS": "/r/k-*"}), "/r/k-*")


if __name__ == "__main__":
    unittest.main()


class ServerTests(unittest.TestCase):
    """A terminal's address is only good on its own Herdr core."""

    A = {"HC_SESSION": "a", "HC_SOCKET": None}

    def test_the_mark_differs_by_server_and_not_by_order(self):
        self.assertEqual(CORE_MARK(self.A), CORE_MARK(dict(reversed(self.A.items()))))
        self.assertNotEqual(CORE_MARK(self.A), CORE_MARK({**self.A, "HC_SESSION": "b"}))

    def test_a_process_is_on_the_server_its_environment_picks(self):
        cases = (
            ({"HC_SESSION": "a"}, True),
            ({"HC_SESSION": "b"}, False),
            ({"HC_SESSION": "a", "HC_SOCKET": "/other"}, False),
            ({}, False),
            # Not readable: unknown is not a match.
            (None, False),
        )
        for env, same in cases:
            with (
                self.subTest(env),
                mock.patch.object(kitty_backend, "process_env", return_value=env),
            ):
                self.assertIs(ON_CORE(7, self.A), same)

    def test_this_process_has_an_environment_that_can_be_read(self):
        env = kitty_backend.process_env(os.getpid())
        self.assertIsNotNone(env)
        self.assertIsNone(kitty_backend.process_env("no"))
        self.assertIsNone(kitty_backend.process_env(None))

    def test_another_servers_terminal_of_the_same_address_is_not_shown(self):
        argv = ["hc", "attach", "t2"]
        mine = {"id": 1, "pid": 5, "cmdline": argv, "user_vars": {}}
        with (
            mock.patch.object(kitty_backend, "core_mark", CORE_MARK),
            mock.patch.object(kitty_backend, "on_core", ON_CORE),
            mock.patch.object(
                kitty_backend, "process_env", return_value={"HC_SESSION": "b"}
            ),
        ):
            self.assertFalse(kitty_backend.shows(mine, "t2", argv, self.A))
            marked = {
                **mine,
                "cmdline": ["zsh"],
                "user_vars": {"side_address": "t2", "side_core": CORE_MARK(self.A)},
            }
            self.assertTrue(kitty_backend.shows(marked, "t2", argv, self.A))
            other = {**self.A, "HC_SESSION": "b"}
            self.assertFalse(kitty_backend.shows(marked, "t2", argv, other))


class SearchLimitTests(unittest.TestCase):
    def test_a_socket_of_another_user_is_not_one_to_ask(self):
        import socket as sockets

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "kitty-1")
            try:
                server = sockets.socket(sockets.AF_UNIX)
            except PermissionError as error:
                self.skipTest(f"no Unix sockets here: {error}")
            with server:
                server.bind(path)
                server.listen()
                self.assertEqual(live_sockets(path), [path])
                with mock.patch.object(os, "getuid", return_value=os.getuid() + 1):
                    self.assertEqual(live_sockets(path), [])

    def test_a_kitty_that_never_lists_its_windows_leaves_the_hosts_viewer(self):
        limits = []

        def hung(*argv: str, timeout: float | None = None):
            if argv[:1] == ("kitty",):
                limits.append(timeout)
                raise subprocess.TimeoutExpired(argv, timeout or 0)
            return done(returncode=1, stderr="no Herdr window")

        environ = {"HC_TERMINAL_ID": "t2"}
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch.object(kitty_backend, "live_sockets", return_value=["/k/a"]),
        ):
            view = backends.select_viewer(HerdrHost(hung), hung, environ)
        self.assertIsInstance(view, HerdrViewer)
        self.assertEqual(len(limits), 1)
        self.assertLessEqual(limits[0], kitty_backend.LIST_SECONDS)

    def test_every_call_to_kitty_has_a_time_limit(self):
        limits = []

        def timed(*argv: str, timeout: float | None = None):
            limits.append(timeout)
            raise subprocess.TimeoutExpired(argv, timeout or 0)

        view = KittyViewer(HerdrHost(timed), timed, ENV)
        with self.assertRaisesRegex(SideError, "did not answer"):
            view.listing()
        self.assertEqual(limits, [kitty_backend.REMOTE_SECONDS])

    def test_the_look_for_sockets_stops_at_its_deadline(self):
        import socket as sockets
        import time

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "kitty-1")
            try:
                server = sockets.socket(sockets.AF_UNIX)
            except PermissionError as error:
                self.skipTest(f"no Unix sockets here: {error}")
            with server:
                server.bind(path)
                server.listen()
                self.assertEqual(live_sockets(path, time.monotonic() + 5), [path])
                self.assertEqual(live_sockets(path, time.monotonic() - 1), [])

    def test_a_socket_named_outright_is_the_server_whatever_the_folder(self):
        host = HerdrHost(done)
        core = kitty_backend.server_of(host, {"HC_SOCKET": "/s/core"})
        self.assertNotIn("XDG_RUNTIME_DIR", core)
        with mock.patch.object(
            kitty_backend,
            "process_env",
            return_value={"HC_SOCKET": "/s/core", "XDG_RUNTIME_DIR": "/run/user/7"},
        ):
            self.assertTrue(ON_CORE(7, core))

    def test_the_viewer_found_keeps_the_usual_time_limit(self):
        attach = shown(3, ["hc", "attach", "t2"], focused=True)
        screens = Screens(app=False, kitties={"unix:/k/a": os_windows(attach)})
        environ = {"HC_TERMINAL_ID": "t2"}
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch.object(kitty_backend, "live_sockets", return_value=["/k/a"]),
        ):
            view = backends.select_viewer(HerdrHost(screens), screens, environ)
        self.assertIsInstance(view, KittyViewer)
        self.assertEqual(view.seconds, kitty_backend.REMOTE_SECONDS)

    def test_the_runtime_folder_tells_servers_apart_even_when_unset_here(self):
        host = HerdrHost(done)
        core = kitty_backend.server_of(host, {"HC_SESSION": "a"})
        self.assertIn("XDG_RUNTIME_DIR", core)
        self.assertIsNone(core["XDG_RUNTIME_DIR"])
        with mock.patch.object(
            kitty_backend,
            "process_env",
            return_value={"HC_SESSION": "a", "XDG_RUNTIME_DIR": "/run/other"},
        ):
            self.assertFalse(ON_CORE(7, core))
