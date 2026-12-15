"""`side` with kitty on a virtual display: as the Viewer of an isolated Herdr core, and
as the Host itself.

Over Herdr, the agent is `cat` in a core of its own; the kitty window the person has
open runs `hc attach` on it. `side` then opens its shell, and the kitty Viewer puts a
second `hc attach` in a new window. As the Host, the agent is `cat` in a kitty window,
and the side shell another kitty window. All of it is checked through `kitty @ ls` and
`get-text`.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import socket
import subprocess
import tempfile
import unittest
from unittest import mock

from side_shell import backends, cli
from side_shell.backends import SideError
from side_shell.backends.herdr import HerdrViewer
from side_shell.backends.kitty import KittyHost, KittyViewer, live_sockets
from tests.integration.support import (
    HERDR_VARS,
    TMUX_VARS,
    XDG_VARS,
    headless_kitty,
    isolated_herdr,
    printed_address,
    wait_for,
    without,
)
from tests.integration.test_herdr import write_side_command

MISSING = [
    tool for tool in ("hc", "zsh", "jq", "kitty", "xvfb-run") if not shutil.which(tool)
]
MISSING_HOST = [
    tool for tool in ("zsh", "jq", "kitty", "xvfb-run") if not shutil.which(tool)
]
AGENT_WINDOW = 1


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class KittyViewerTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.core = stack.enter_context(isolated_herdr("side-itest-kitty"))
        bin_dir = write_side_command(self.core.root / "bin")
        self.core.env["PATH"] = f"{bin_dir}{os.pathsep}{self.core.env['PATH']}"
        self.agent = self.core.start("agent", "cat")
        # The window the person has open: the agent's terminal, shown in kitty.
        self.kitty = stack.enter_context(
            headless_kitty("hc", "attach", self.agent, env=self.core.env)
        )
        self.environ = {
            **self.core.env,
            "HC_TERMINAL_ID": self.agent,
            "KITTY_LISTEN_ON": self.kitty.address,
        }
        stack.enter_context(contextlib.chdir(self.core.root / "home"))
        # `kitty @ ls` shows the window only once `hc attach` has been started in it.
        self.assertTrue(wait_for(lambda: self.windows()), "kitty has no window")
        self.assertEqual([w["id"] for w in self.windows()], [AGENT_WINDOW])

    # What kitty shows

    def listing(self) -> list[dict]:
        return json.loads(self.kitty.remote("ls"))

    def tabs(self) -> list[dict]:
        return [tab for os_window in self.listing() for tab in os_window["tabs"]]

    def windows(self) -> list[dict]:
        return [window for tab in self.tabs() for window in tab["windows"]]

    def side_window(self, address: str) -> dict:
        found = [
            w for w in self.windows() if w["user_vars"].get("side_address") == address
        ]
        self.assertEqual(len(found), 1, f"windows for {address}: {found}")
        return found[0]

    def active_window(self) -> int:
        (active,) = [
            w["id"]
            for tab in self.tabs()
            if tab["is_active"]
            for w in tab["windows"]
            if w["is_active"]
        ]
        return active

    def text(self, window: int) -> str:
        return self.kitty.remote("get-text", "--match", f"id:{window}")

    def wait_for_text(self, window: int, text: str) -> str:
        screen = wait_for(lambda: text in self.text(window) and self.text(window))
        self.assertTrue(
            screen, f"{text!r} never showed in window {window}:\n{self.text(window)}"
        )
        return screen

    # What a person types

    def open_shell(self, *, place: str = "right") -> str:
        """`side` (or `side --tab`), in this process; the address it printed."""
        out = io.StringIO()
        with (
            mock.patch.dict(
                os.environ, {**self.environ, "SIDE_VIEWER": "kitty"}, clear=True
            ),
            contextlib.redirect_stdout(out),
        ):
            cli.open_shell(place=place)  # type: ignore[arg-type]
        self.assertRegex(
            out.getvalue(), r"^side shell 1 \(\S+\) opened .* in kitty\.\n$"
        )
        return printed_address(out.getvalue())

    def side_in_a_fresh_process(self, *args: str) -> str:
        done = subprocess.run(
            ["side", *args],
            env={**self.environ, "SIDE_VIEWER": "kitty"},
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    # Tests

    def test_a_side_shell_opens_in_a_split_to_the_right(self):
        address = self.open_shell()
        side = self.side_window(address)
        self.assertEqual(side["cmdline"][1:], ["attach", address])
        # The same tab as the agent's window, side by side: the same height.
        (tab,) = self.tabs()
        self.assertEqual({w["id"] for w in tab["windows"]}, {AGENT_WINDOW, side["id"]})
        agent = next(w for w in tab["windows"] if w["id"] == AGENT_WINDOW)
        self.assertEqual(agent["lines"], side["lines"])
        # It is the side terminal: what the Host runs there shows in it.
        self.core.run("send", cli.shell_name(self.agent, 1), "echo SIDE-$((40 + 2))")
        self.wait_for_text(side["id"], "SIDE-42")
        self.assertNotIn("SIDE-42", self.text(AGENT_WINDOW))

    def test_a_side_shell_opens_in_a_split_below(self):
        address = self.open_shell(place="down")
        side = self.side_window(address)
        (tab,) = self.tabs()
        self.assertEqual({w["id"] for w in tab["windows"]}, {AGENT_WINDOW, side["id"]})
        # One above the other: the same width.
        agent = next(w for w in tab["windows"] if w["id"] == AGENT_WINDOW)
        self.assertEqual(agent["columns"], side["columns"])
        self.core.run("send", cli.shell_name(self.agent, 1), "echo DOWN-$((40 + 2))")
        self.wait_for_text(side["id"], "DOWN-42")

    def test_a_side_shell_opens_in_a_tab(self):
        address = self.open_shell(place="tab")
        side = self.side_window(address)
        tabs = self.tabs()
        self.assertEqual(len(tabs), 2)
        own = next(
            tab for tab in tabs if side["id"] in [w["id"] for w in tab["windows"]]
        )
        self.assertEqual([w["id"] for w in own["windows"]], [side["id"]])
        self.core.run("send", cli.shell_name(self.agent, 1), "echo TAB-$((40 + 2))")
        self.wait_for_text(side["id"], "TAB-42")

    def test_a_later_process_finds_the_window_and_focuses_it(self):
        address = self.open_shell()
        side = self.side_window(address)
        self.assertEqual(self.active_window(), side["id"])
        self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
        self.assertEqual(self.active_window(), AGENT_WINDOW)
        # A new process knows only the address: it must find the window, not open one.
        printed = self.side_in_a_fresh_process()
        self.assertEqual(printed, f"side shell 1 ({address}) focused in kitty.\n")
        self.assertEqual(len(self.windows()), 2)
        self.assertEqual(self.active_window(), side["id"])

    def test_a_side_typed_in_the_side_shell_reaches_kitty_too(self):
        address = self.open_shell(place="tab")
        side = self.side_window(address)
        shell = cli.shell_name(self.agent, 1)
        # The Host started the shell with its own environment: the socket came from `side`.
        self.core.run("send", shell, "echo SOCKET-$KITTY_LISTEN_ON")
        self.wait_for_text(side["id"], f"SOCKET-{self.kitty.address}")
        self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
        self.core.run("send", shell, "side")
        self.wait_for_text(side["id"], f"side shell 1 ({address}) focused in kitty.")
        self.assertEqual(len(self.windows()), 2)
        self.assertEqual(self.active_window(), side["id"])

    def test_kitty_is_chosen_for_a_herdr_host_with_no_app_window(self):
        # A `herdr-app` that says there is no window, as in a remote session.
        fake = self.core.root / "fake-bin"
        fake.mkdir()
        (fake / "herdr-app").write_text(
            "#!/bin/sh\necho 'no Herdr window' >&2\nexit 1\n"
        )
        (fake / "herdr-app").chmod(0o755)
        environ = {**self.environ, "PATH": f"{fake}{os.pathsep}{self.environ['PATH']}"}
        with mock.patch.dict(os.environ, environ, clear=True):
            host = cli.current_host()
            self.assertIsInstance(cli.current_viewer(host), KittyViewer)
            # Without the socket variable it stays Herdr's own, which says there is no window.
            del os.environ["KITTY_LISTEN_ON"]
            viewer = cli.current_viewer(host)
            self.assertIsInstance(viewer, HerdrViewer)
            self.assertTrue(viewer.no_window())
        self.assertIn("kitty", backends.BACKENDS)

    def fake_app(self, shows: bool) -> str:
        """A `herdr-app` with a window, showing the agent's terminal or not; its folder."""
        fake = self.core.root / "fake-bin"
        fake.mkdir(exist_ok=True)
        terminals = [{"terminal": self.agent, "pane": "p1"}] if shows else []
        listing = json.dumps({"spaces": [{"tabs": [{"terminals": terminals}]}]})
        (fake / "herdr-app").write_text(f"#!/bin/sh\necho '{listing}'\n")
        (fake / "herdr-app").chmod(0o755)
        return str(fake)

    def test_the_kitty_showing_the_agent_is_found_without_its_variable(self):
        # Beside the live kitty, a socket file whose kitty has gone: nothing answers.
        dead = self.kitty.root / "kitty-1"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as gone:
            gone.bind(str(dead))
        environ = {
            **self.environ,
            "PATH": f"{self.fake_app(shows=False)}{os.pathsep}{self.environ['PATH']}",
            "SIDE_KITTY_SOCKETS": str(self.kitty.root / "kitty-*"),
        }
        del environ["KITTY_LISTEN_ON"]
        self.assertEqual(live_sockets(environ["SIDE_KITTY_SOCKETS"]), [
            str(self.kitty.socket)
        ])  # fmt: skip
        with mock.patch.dict(os.environ, environ, clear=True):
            viewer = cli.current_viewer(cli.current_host())
            self.assertIsInstance(viewer, KittyViewer)
            self.assertEqual(viewer.socket, self.kitty.address)
            # The Herdr app showing it too, without kitty having the focus: the app.
            self.kitty.remote("launch", "--type=os-window", "cat")
            showing = self.fake_app(shows=True)
            os.environ["PATH"] = f"{showing}{os.pathsep}{environ['PATH']}"
            self.assertIsInstance(cli.current_viewer(cli.current_host()), HerdrViewer)
            # And with the focus on kitty's window of it: kitty.
            self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
            self.assertIsInstance(cli.current_viewer(cli.current_host()), KittyViewer)
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cli.open_shell()
        address = printed_address(out.getvalue())
        self.assertEqual(self.side_window(address)["cmdline"][1:], ["attach", address])

    def test_window_opens_an_os_window(self):
        address = self.open_shell(place="window")
        side = self.side_window(address)
        self.assertEqual(len(self.listing()), 2)
        (own,) = [
            o for o in self.listing()
            if side["id"] in [w["id"] for t in o["tabs"] for w in t["windows"]]
        ]  # fmt: skip
        self.assertEqual(len([w for t in own["tabs"] for w in t["windows"]]), 1)


class KittyAlone(unittest.TestCase):
    """kitty alone: the agent (`cat`) runs in a kitty window, and so does the side shell."""

    # kitty settings for the test's kitty, over the helper's own.
    OPTIONS: dict[str, str] = {}

    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        for name in ("home", "run", "bin"):
            (root / name).mkdir()
        (root / "run").chmod(0o700)
        write_side_command(root / "bin")
        # kitty's environment is every window's: no real home, no Herdr, no tmux.
        env = without(os.environ, HERDR_VARS + XDG_VARS + TMUX_VARS)
        env.update(
            HOME=str(root / "home"),
            XDG_RUNTIME_DIR=str(root / "run"),
            PATH=f"{root / 'bin'}{os.pathsep}{env['PATH']}",
        )
        self.kitty = stack.enter_context(
            headless_kitty("cat", env=env, options=self.OPTIONS)
        )
        self.assertTrue(wait_for(lambda: self.windows()), "kitty has no window")
        pid = self.kitty.socket.name.removeprefix("kitty-")
        # From here on, this process is `side` typed in the agent's window.
        self.environ = {
            **self.kitty.env,
            "KITTY_WINDOW_ID": str(AGENT_WINDOW),
            "KITTY_PID": pid,
            "KITTY_LISTEN_ON": self.kitty.address,
            "TERM": "xterm-kitty",
        }
        stack.enter_context(mock.patch.dict(os.environ, self.environ, clear=True))
        stack.enter_context(contextlib.chdir(root / "home"))

    def listing(self) -> list[dict]:
        return json.loads(self.kitty.remote("ls"))

    def windows(self) -> list[dict]:
        return [w for o in self.listing() for t in o["tabs"] for w in t["windows"]]

    def window(self, id: str) -> dict:
        (found,) = [w for w in self.windows() if str(w["id"]) == id]
        return found

    def text(self, window: str | int) -> str:
        return self.kitty.remote(
            "get-text", "--match", f"id:{window}", "--extent", "all"
        )

    def wait_for_text(self, window: str | int, text: str, count: int = 1) -> str:
        screen = wait_for(
            lambda: (s := self.text(window)).count(text) >= count and s, timeout=15
        )
        self.assertTrue(
            screen, f"{text!r} never showed in {window}:\n{self.text(window)}"
        )
        return screen

    def open(self, **kwargs) -> str:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            cli.open_shell(**kwargs)
        self.printed = out.getvalue()
        self.assertRegex(self.printed, r"side shell \d+ \(\d+\) opened .*\n$")
        return printed_address(self.printed)

    def type(self, line: str, shows: str, slot: int = 1) -> None:
        host = cli.current_host()
        host.send(cli.shell_name(str(AGENT_WINDOW), slot), line)
        self.wait_for_text(host.window(cli.shell_name(str(AGENT_WINDOW), slot)), shows)

    def tabs(self) -> list[dict]:
        return [t for o in self.listing() for t in o["tabs"]]


@unittest.skipIf(MISSING_HOST, f"not installed: {', '.join(MISSING_HOST)}")
class KittyHostTests(KittyAlone):
    # Tests

    def test_it_is_picked_from_the_window_alone(self):
        host = cli.current_host()
        self.assertIsInstance(host, KittyHost)
        viewer = cli.current_viewer(host)
        self.assertIsInstance(viewer, KittyViewer)
        self.assertTrue(viewer.own)
        # Without KITTY_LISTEN_ON: the socket the recommended config gives this kitty.
        environ = {**self.environ}
        del environ["KITTY_LISTEN_ON"]
        self.assertEqual(KittyHost(cli.run, environ).socket, self.kitty.address)

    def test_a_side_shell_opens_to_the_right_and_runs_commands(self):
        address = self.open()
        side = self.window(address)
        self.assertEqual(side["user_vars"]["side_name"], cli.shell_name("1"))
        (tab,) = [t for o in self.listing() for t in o["tabs"]]
        self.assertEqual({w["id"] for w in tab["windows"]}, {AGENT_WINDOW, side["id"]})
        # Focus went to it, as tmux does.
        self.assertTrue(side["is_focused"])
        self.type("echo SIDE-$((40 + 2))", "SIDE-42")
        self.assertNotIn("SIDE-42", self.text(AGENT_WINDOW))
        # The recorder is the side shell's own program; the agent's is cat.
        found = cli.current_host().lookup(cli.shell_name("1"))
        assert found is not None
        self.assertTrue(cli.is_recorder(found.foreground_argv))
        self.assertEqual(cli.current_host().foreground_argv("1"), ("cat",))

    def test_down_opens_below(self):
        address = self.open(place="down")
        self.assertEqual(
            self.printed, f"side shell 1 ({address}) opened below in kitty.\n"
        )
        (tab,) = self.tabs()
        self.assertEqual(
            {w["id"] for w in tab["windows"]}, {AGENT_WINDOW, int(address)}
        )
        self.assertEqual(
            self.window(address)["columns"], self.window(str(AGENT_WINDOW))["columns"]
        )

    def test_tab_and_window(self):
        self.open(place="tab")
        tabs = [t for o in self.listing() for t in o["tabs"]]
        self.assertEqual(len(tabs), 2)
        self.assertEqual(len(self.listing()), 1)
        address = self.open(new=True, place="window")
        self.assertEqual(len(self.listing()), 2)
        self.assertEqual(self.window(address)["user_vars"]["side_name"], "side-1-2")

    def test_read_gives_the_screen_and_lines_above_it(self):
        self.open()
        name = cli.shell_name("1")
        rows = self.window(cli.current_host().window(name))["lines"]
        self.type(f"seq 1 {rows + 50}; echo DONE-$((1 + 1))", "DONE-2")
        host = cli.current_host()
        everything = host.read(name)
        screen = host.read(name, 0)
        above = host.read(name, 5)
        self.assertIn("\n1\n", everything)
        self.assertNotIn("\n1\n", screen)
        self.assertTrue(above.endswith(screen), (above, screen))
        self.assertEqual(len(above.splitlines()) - len(screen.splitlines()), 5)
        # A long line is the rows the screen shows, as in tmux.
        width = self.window(host.window(name))["columns"]
        self.type(f"printf 'x%.0s' $(seq 1 {width * 2 - 3}); echo; echo WIDE", "WIDE")
        rows = "\n" + "x" * width + "\n" + "x" * (width - 3) + "\n"
        self.assertIn(rows, host.read(name, 0))

    def test_send_and_tell_type_the_text_as_it_is(self):
        self.open()
        text = 'it\'s "a" \\n $HOME `x` -n'
        argv = cli.current_host().tell_argv(str(AGENT_WINDOW), text)
        subprocess.run(argv, env=self.environ, check=True, timeout=30)
        # cat shows the line as it is typed, then once more when Enter reaches it.
        self.wait_for_text(AGENT_WINDOW, text, count=2)
        # A line break is typed as it is: cat gets two lines. The echo and cat's copy
        # can interleave, so only the count is checked.
        argv = cli.current_host().tell_argv(str(AGENT_WINDOW), "first\nsecond")
        subprocess.run(argv, env=self.environ, check=True, timeout=30)
        screen = self.wait_for_text(AGENT_WINDOW, "second", count=2)
        self.assertEqual(screen.count("first"), 2, screen)

    def test_tell_fails_where_the_window_is_gone(self):
        # send-text succeeds when no window has the id; the note must not count as sent.
        argv = cli.current_host().tell_argv("77", "closing note")
        result = subprocess.run(
            argv, env=self.environ, capture_output=True, text=True, timeout=30
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No matching windows", result.stderr)

    def test_notes_wait_for_the_digest_and_push_types_them(self):
        host = cli.current_host()
        self.open()
        host.send(cli.shell_name("1"), "false")
        self.type("echo after-$((1 + 1))", "after-2")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.digest({})
        self.assertIn("cmd=false", out.getvalue())
        self.assertNotIn("false", self.text(AGENT_WINDOW))
        # A shell opened with --push types its failure into the agent's window.
        self.open(new=True, push=True)
        host.send(cli.shell_name("1", 2), "false")
        self.wait_for_text(AGENT_WINDOW, "cmd=false")

    def test_a_side_typed_in_the_side_shell_finds_its_window(self):
        address = self.open()
        self.kitty.remote("focus-window", "--match", f"id:{AGENT_WINDOW}")
        self.type("side", f"side shell 1 ({address}) focused in kitty.")
        self.assertEqual(len(self.windows()), 2)
        self.assertTrue(self.window(address)["is_focused"])


@unittest.skipIf(MISSING_HOST, f"not installed: {', '.join(MISSING_HOST)}")
class KittyTallLayoutTests(KittyAlone):
    """kitty in its tall layout, splits enabled too: side splits only in splits."""

    OPTIONS = {"enabled_layouts": "tall,splits"}

    def test_with_no_flag_it_opens_a_tab_and_says_how_to_split(self):
        (tab,) = self.tabs()
        self.assertEqual(tab["layout"], "tall")
        address = self.open()
        hint = (
            f"To split, run: kitty @ --to {self.kitty.address} goto-layout"
            f" --match window_id:{AGENT_WINDOW} splits"
        )
        self.assertEqual(
            self.printed,
            "right and down not possible here (kitty layout tall).\n"
            f"{hint}\n"
            f"side shell 1 ({address}) opened in a new tab in kitty.\n",
        )
        self.assertEqual(len(self.tabs()), 2)
        # The layout is the person's: side left it as it was.
        self.assertEqual(self.tabs()[0]["layout"], "tall")
        # The command it printed switches the agent's tab, from anywhere.
        subprocess.run(
            shlex.split(hint.removeprefix("To split, run: ")),
            env=self.environ,
            check=True,
            timeout=30,
        )

        def agents_tab() -> dict:
            (found,) = [
                t
                for t in self.tabs()
                if AGENT_WINDOW in [w["id"] for w in t["windows"]]
            ]
            return found

        self.assertEqual(agents_tab()["layout"], "splits")
        address = self.open(new=True, place="down")
        self.assertIn(int(address), [w["id"] for w in agents_tab()["windows"]])

    def test_a_split_demanded_is_refused_and_starts_nothing(self):
        for place in ("right", "down"):
            with (
                self.subTest(place),
                self.assertRaisesRegex(
                    SideError,
                    rf"^--{place} not possible here \(kitty layout tall\)\. To split,"
                    " run: kitty @ ",
                ),
            ):
                cli.open_shell(place=place)
        self.assertEqual(len(self.windows()), 1)
        self.assertIsNone(cli.live_address(cli.shell_name(str(AGENT_WINDOW))))


@unittest.skipIf(MISSING, f"not installed: {', '.join(MISSING)}")
class KittyStartedElsewhereTests(unittest.TestCase):
    """kitty was started without the core's variables: `side` passes them on."""

    def test_the_side_window_attaches_to_the_core_side_runs_with(self):
        with contextlib.ExitStack() as stack:
            core = stack.enter_context(isolated_herdr("side-itest-kitty-env"))
            # kitty's own environment names another core, which nothing ever starts:
            # an `hc attach` that reached it would find no such terminal and end.
            other = stack.enter_context(isolated_herdr("side-itest-kitty-other"))
            bin_dir = write_side_command(core.root / "bin")
            core.env["PATH"] = f"{bin_dir}{os.pathsep}{core.env['PATH']}"
            agent = core.start("agent", "cat")
            kitty = stack.enter_context(headless_kitty("cat", env=other.env))
            self.assertTrue(
                wait_for(lambda: json.loads(kitty.remote("ls"))), "kitty has no window"
            )
            environ = {
                **core.env,
                "HC_TERMINAL_ID": agent,
                "KITTY_LISTEN_ON": kitty.address,
                "SIDE_VIEWER": "kitty",
            }
            stack.enter_context(contextlib.chdir(core.root / "home"))
            with (
                mock.patch.dict(os.environ, environ, clear=True),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                cli.open_shell(place="tab")
                address = printed_address(out.getvalue())
                core.run("send", cli.shell_name(agent, 1), "echo ENV-$((40 + 2))")

            def side_window() -> dict | None:
                for os_window in json.loads(kitty.remote("ls")):
                    for tab in os_window["tabs"]:
                        for window in tab["windows"]:
                            if window["user_vars"].get("side_address") == address:
                                return window
                return None

            def shows() -> bool:
                window = side_window()
                return bool(window) and "ENV-42" in kitty.remote(
                    "get-text", "--match", f"id:{window['id']}", check=False
                )

            self.assertTrue(wait_for(shows, timeout=15), side_window())
            # The other core was never reached, so it never started.
            self.assertEqual(list((other.root / "run").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
