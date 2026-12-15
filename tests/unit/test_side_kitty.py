"""The kitty Viewer: argv it builds, how it finds windows in `kitty @ ls`, its errors."""

import json
import os
import subprocess
import unittest
from unittest import mock

from side_shell import backends
from side_shell.backends import SideError
from side_shell.backends.herdr import HerdrHost, HerdrViewer
from side_shell.backends.kitty import KittyViewer, listen_address, same_command

SOCKET = "unix:/run/user/1000/kitty-77"
ENV = {"KITTY_LISTEN_ON": SOCKET}
UNREACHABLE = f"Error: Failed to connect to {SOCKET} with error: no such file\n"


def done(
    stdout: str = "", returncode: int = 0, stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def window(id: int, cmdline: list[str], **user_vars: str) -> dict:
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
            SideError, r"add `enabled_layouts splits,\*`.*side --tab"
        ):
            view.show("t9", "right")
        self.assertEqual(kitty.sent("launch"), [])

    def test_splits_enabled_but_not_current_says_how_to_switch(self):
        ls = listing([], layout="tall", enabled=("tall", "splits"))
        view, kitty = viewer(Kitty(done(ls)))
        with self.assertRaisesRegex(SideError, "tall layout.*goto-layout splits"):
            view.show("t9", "right")
        self.assertEqual(kitty.sent("launch"), [])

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

    def test_the_note_gives_the_command_to_attach_by_hand(self):
        note = viewer()[0].no_window_note("t9")
        self.assertIn(SOCKET, note)
        self.assertTrue(note.endswith("attach it with: hc attach t9"), note)


class Herdr:
    """A runner for the Herdr viewer: `herdr-app ls` says whether a window exists."""

    def __init__(self, window: bool):
        self.window = window
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if self.window:
            return done(json.dumps({"spaces": []}))
        return done("", 1, "no Herdr window")


class SelectionTests(unittest.TestCase):
    def select(self, environ: dict[str, str], window: bool):
        runner = Herdr(window)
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
        self.assertEqual(runner.calls, [("herdr-app", "ls")])
        view, _ = self.select({"SIDE_KITTY_SOCKET": "unix:/s"}, window=False)
        self.assertIsInstance(view, KittyViewer)

    def test_herdr_app_users_see_no_change(self):
        # A Herdr window exists: kitty's variable changes nothing.
        view, _ = self.select(ENV, window=True)
        self.assertIsInstance(view, HerdrViewer)
        # No kitty variable: Herdr's viewer is not even asked whether it has a window.
        view, runner = self.select({}, window=False)
        self.assertIsInstance(view, HerdrViewer)
        self.assertEqual(runner.calls, [])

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


if __name__ == "__main__":
    unittest.main()
