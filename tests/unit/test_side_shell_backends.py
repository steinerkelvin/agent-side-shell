"""How `side` picks its Host and Viewer, and what callers ask of them."""

import contextlib
import io
import itertools
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from side_shell import backends, cli
from side_shell.backends import Backend, Capabilities, SideError
from side_shell.backends.herdr import HerdrHost, HerdrViewer


def done(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess([], returncode, stdout, "")


class SelectionTests(unittest.TestCase):
    def test_herdr_is_detected_from_its_variables_or_taken_by_default(self):
        for environ in ({"HC_TERMINAL_ID": "t2"}, {"SIDE_OWNER": "t2"}, {}):
            with self.subTest(environ):
                host = backends.select_host(done, environ)
                self.assertIsInstance(host, HerdrHost)
                viewer = backends.select_viewer(host, done, environ)
                self.assertIsInstance(viewer, HerdrViewer)
                self.assertIs(viewer.host, host)

    def test_tmux_inside_a_herdr_terminal_is_tmux_unless_told_otherwise(self):
        both = {"HC_TERMINAL_ID": "t2", "TMUX_PANE": "%1"}
        self.assertEqual(backends.host_name({**both, "TERM_PROGRAM": "tmux"}), "tmux")
        self.assertEqual(backends.host_name({**both, "TERM": "tmux-256color"}), "tmux")
        # A Herdr terminal that only inherited the pane variable sets its own names.
        inherited = {**both, "TERM_PROGRAM": "ghostty", "TERM": "xterm-256color"}
        self.assertEqual(backends.host_name(inherited), "herdr")
        told = {**both, "TERM_PROGRAM": "tmux", "SIDE_HOST": "herdr"}
        self.assertEqual(backends.host_name(told), "herdr")

    def test_an_explicit_choice_wins_and_an_unknown_name_is_an_error(self):
        with self.assertRaisesRegex(SideError, "unknown host 'nope'; known: herdr"):
            backends.select_host(done, {"SIDE_HOST": "nope", "HC_TERMINAL_ID": "t2"})
        host = backends.select_host(done, {})
        with self.assertRaisesRegex(SideError, "unknown viewer 'nope'"):
            backends.select_viewer(host, done, {"SIDE_VIEWER": "nope"})

    def test_a_viewer_only_backend_is_not_a_host(self):
        extra = {"view": Backend(viewer="side_shell.backends.herdr:HerdrViewer")}
        with mock.patch.dict(backends.BACKENDS, extra):
            with self.assertRaisesRegex(SideError, "view is not a host"):
                backends.select_host(done, {"SIDE_HOST": "view"})
            host = backends.select_host(done, {"SIDE_VIEWER": "view"})
            viewer = backends.select_viewer(host, done, {"SIDE_VIEWER": "view"})
            self.assertIs(viewer.host, host)

    def test_herdr_holds_a_message_while_the_agent_has_a_draft(self):
        self.assertTrue(HerdrHost(done).capabilities.holds_while_draft)


class BareTerminalTests(unittest.TestCase):
    def test_with_no_terminal_system_the_error_names_the_ones_that_work(self):
        # Herdr is the fallback Host: its error is what a bare terminal gets.
        with mock.patch.dict(os.environ, {}, clear=True):
            host = backends.select_host(environ={})
            for ask in (host.own_terminal, host.agent_terminal):
                with self.assertRaises(SideError) as raised:
                    ask()
                said = str(raised.exception)
                for name in ("hc run", "tmux", "kitty"):
                    self.assertIn(name, said)
                self.assertNotIn("Herdr app", said)


class NoHoldHost(HerdrHost):
    capabilities = Capabilities(holds_while_draft=False)


class CapabilityTests(unittest.TestCase):
    def test_a_host_that_cannot_hold_leaves_the_closed_note_to_the_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_RUNTIME_DIR": tmp, "HC_TERMINAL_ID": "t2", "SIDE_OWNER": ""}
            record = {"exit": 0, "dur": 1.0, "cwd": "/x", "cmd": "ls"}
            sent = mock.Mock()
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(cli, "current_host", lambda: NoHoldHost(done)),
                mock.patch.object(cli, "run_detachable", sent),
            ):
                spool = cli.spool_dir("t2")
                spool.mkdir(parents=True)
                (spool / "5.0.json").write_text(json.dumps(record))
                self.assertEqual(cli.note(1, None), 0)
                sent.assert_not_called()
                with contextlib.redirect_stdout(io.StringIO()) as shown:
                    cli.digest()
            self.assertIn("cmd=ls", shown.getvalue())


class AttachTests(unittest.TestCase):
    def test_herdr_attaches_with_hc_and_says_so_as_one_line(self):
        host = HerdrHost(done)
        self.assertEqual(host.attach_argv("t9"), ["hc", "attach", "t9"])
        self.assertEqual(host.attach_hint("t9"), "hc attach t9")


class EnvViewer(HerdrViewer):
    def shell_env(self):
        # A Viewer that is found through the environment, and one name it must not take.
        return {"VIEWER_SOCKET": "unix:/v.sock", "SIDE_OWNER": "wrong"}


class ShellEnvTests(unittest.TestCase):
    def start(self, viewer: type[HerdrViewer]) -> dict[str, str]:
        calls = []

        def fake(*argv: str) -> subprocess.CompletedProcess[str]:
            calls.append(argv)
            return done(json.dumps({"address": "t9"}))

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ, {"XDG_RUNTIME_DIR": tmp, "HC_TERMINAL_ID": "t2"}
            ),
            mock.patch.object(cli, "run", fake),
            mock.patch.object(cli, "current_viewer", lambda host: viewer(host, fake)),
        ):
            cli.start_shell("t2", 1)
        # hc runs `env NAME=value ... <recorder>`: the side shell's environment.
        run = calls[0]
        after = list(run[run.index("--") + 1 :])
        self.assertEqual(after[0], "env")
        assignments = itertools.takewhile(lambda arg: "=" in arg, after[1:])
        return dict(arg.split("=", 1) for arg in assignments)

    def test_herdr_adds_nothing(self):
        env = self.start(HerdrViewer)
        self.assertEqual(env["SIDE_VIEWER"], "herdr")
        self.assertNotIn("VIEWER_SOCKET", env)

    def test_a_viewers_environment_reaches_the_side_shell_under_sides_own(self):
        env = self.start(EnvViewer)
        self.assertEqual(env["VIEWER_SOCKET"], "unix:/v.sock")
        self.assertEqual(env["SIDE_OWNER"], "t2")


class StateDir(unittest.TestCase):
    def test_a_side_shell_uses_the_folder_its_opener_used(self) -> None:
        env = {"SIDE_STATE_DIR": "/run/a/side-shell", "XDG_RUNTIME_DIR": "/run/b"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(cli.state_dir(), Path("/run/a/side-shell"))

    def test_without_a_runtime_dir_it_uses_the_state_folder_never_a_shared_one(
        self,
    ) -> None:
        with mock.patch.dict(os.environ, {"XDG_STATE_HOME": "/s"}, clear=True):
            self.assertEqual(cli.state_dir(), Path("/s/side-shell"))
        with (
            mock.patch.dict(os.environ, {"HOME": "/home/u"}, clear=True),
            mock.patch.object(Path, "home", lambda: Path("/home/u")),
        ):
            self.assertEqual(cli.state_dir(), Path("/home/u/.local/state/side-shell"))
            self.assertFalse(
                cli.state_dir().is_relative_to(Path(tempfile.gettempdir()))
            )

    def test_the_folders_it_makes_are_private(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_STATE_HOME": f"{tmp}/state", "HC_TERMINAL_ID": "t2"}
            with mock.patch.dict(os.environ, env, clear=True):
                spool = cli.spool_dir("t2", 2)
                cli.spool_record(spool, {"text": "hi"})
                for folder in (cli.state_root(), spool.parent, spool):
                    self.assertEqual(folder.stat().st_mode & 0o777, 0o700, folder)
                cli.write_zdotdir()
                zdotdir = cli.state_dir() / "zdotdir"
                self.assertEqual(zdotdir.stat().st_mode & 0o777, 0o700)

    def test_herdr_keeps_one_folder_for_its_core(self) -> None:
        env = {"XDG_RUNTIME_DIR": "/run/u", "HC_TERMINAL_ID": "t2", "TMUX": "/s,1,0"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(cli.state_dir(), Path("/run/u/side-shell"))
            self.assertEqual(cli.spool_dir("t2"), Path("/run/u/side-shell/t2"))


class LauncherTests(unittest.TestCase):
    def test_an_installed_program_is_run_as_itself(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp, "side")
            program.write_text("#!/bin/sh\n")
            program.chmod(0o755)
            with mock.patch.object(cli.sys, "argv", [str(program), "new"]):
                self.assertEqual(cli.launcher(), [str(program)])

    def test_otherwise_this_interpreter_runs_this_package(self) -> None:
        for argv0 in ("-c", cli.__file__, "side"):
            with (
                self.subTest(argv0),
                mock.patch.object(cli.sys, "argv", [argv0]),
                contextlib.chdir(tempfile.gettempdir()),
            ):
                launched = cli.launcher()
                self.assertEqual(launched[0], sys.executable)
                # It runs, with an empty environment: no PATH, no PYTHONPATH.
                done = subprocess.run(
                    [*launched, "--help"], capture_output=True, text=True, env={}
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("side tell", done.stdout)

    def test_the_side_shell_is_handed_it(self) -> None:
        env = ShellEnvTests().start(HerdrViewer)
        self.assertEqual(shlex.split(env["SIDE_BIN"]), cli.launcher())


if __name__ == "__main__":
    unittest.main()
